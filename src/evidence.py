"""Read a local raw image once and return a digest only for a stable read."""

import hashlib
import os
import stat
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter_ns


CHUNK_SIZE = 1024 * 1024
_PREFIX_SIZE = 512
_CHANGED = "The image changed or was replaced during reading."


@dataclass(frozen=True)
class ImageDigest:
    path: Path
    size: int
    sha256: str
    timestamp: str
    prefix: bytes = field(default=b"", repr=False)
    captures: tuple[tuple[int, bytes], ...] = field(default=(), repr=False, compare=False)


class EvidenceError(Exception):
    """The image cannot be read or the result would be unreliable."""


class ReadCancelled(Exception):
    """The caller requested cancellation."""


def _local_image(path: str | Path) -> Path:
    raw = os.fspath(path)
    if raw.startswith(("//", "\\\\")) or "://" in raw or "\0" in raw:
        raise EvidenceError("Choose a local image file.")
    path = Path(path).absolute()
    if path.suffix.lower() not in {".dd", ".img"}:
        raise EvidenceError("Choose a .dd or .img file.")
    if os.name == "nt":
        # A mapped drive or a link can resolve to a UNC path.
        if os.path.isreserved(path) or path.resolve(strict=True).drive.startswith("\\\\"):
            raise EvidenceError("Choose a local image file.")
    return path


def _check_unchanged(before: os.stat_result, after: os.stat_result) -> None:
    if (
        not os.path.samestat(before, after)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise EvidenceError(_CHANGED)


@contextmanager
def stable_image(path: str | Path):
    """Check the path and the same open handle on both sides of a read."""
    try:
        path = _local_image(path)
        selected = path.stat()
        if not stat.S_ISREG(selected.st_mode):
            raise EvidenceError("Choose a regular image file.")
        if selected.st_size == 0:
            raise EvidenceError("The image file is empty.")

        with open(path, "rb") as image:
            initial = os.fstat(image.fileno())
            _check_unchanged(selected, initial)
            yield path, image, initial.st_size
            _check_unchanged(initial, os.fstat(image.fileno()))

        # The path may now refer to a different file than the open handle did.
        _check_unchanged(initial, path.stat())
    except FileNotFoundError as exc:
        raise EvidenceError("Image file not found.") from exc
    except PermissionError as exc:
        raise EvidenceError("Permission denied when accessing the image.") from exc
    except OSError as exc:
        raise EvidenceError("Could not open or read the image.") from exc

def hash_stream(path, image, size, *, cancelled, on_progress, on_block=None, timing=None):
    """Hash the stream at its current position. Only a complete pass is valid."""
    digest = hashlib.sha256()
    prefix = bytearray()
    done = 0
    while True:
        if cancelled():
            raise ReadCancelled
        if timing is not None:
            t = perf_counter_ns()
        block = image.read(CHUNK_SIZE)
        if timing is not None:
            timing["read"] += perf_counter_ns() - t
        if not block:
            break
        if done + len(block) > size:
            raise EvidenceError(_CHANGED)
        if len(prefix) < _PREFIX_SIZE:
            prefix.extend(block[:_PREFIX_SIZE - len(prefix)])
        if on_block is not None:
            on_block(done, block)
        if timing is not None:
            t = perf_counter_ns()
        digest.update(block)
        if timing is not None:
            timing["image_hash"] += perf_counter_ns() - t
        done += len(block)
        on_progress(done, size)
    if done != size:
        raise EvidenceError(_CHANGED)
    return ImageDigest(path, done, digest.hexdigest(),
                       datetime.now(UTC).isoformat(timespec="seconds"), bytes(prefix))


class RangeCollector:
    """Collect disjoint spans with a forward-only cursor, independent of chain order."""

    def __init__(self, ranges, size, byte_limit):
        self.spans = sorted(ranges)
        previous_end = total = 0
        for start, end in self.spans:
            total += end - start
            if not previous_end <= start < end <= size or total > byte_limit:
                raise EvidenceError("Out-of-bounds or overlapping capture ranges.")
            previous_end = end
        self._next = 0
        self._partial = bytearray()
        self._complete = {}

    def consume(self, offset, block):
        stop = offset + len(block)
        while self._next < len(self.spans):
            start, end = self.spans[self._next]
            if start >= stop:
                break
            cursor = start + len(self._partial)
            if cursor < offset:
                raise EvidenceError(f"Missing bytes at offset {cursor}.")
            self._partial.extend(block[cursor-offset:min(end, stop)-offset])
            if end > stop:
                break
            self._complete[start] = bytes(self._partial)
            self._partial.clear()
            self._next += 1

    def finish(self):
        if self._next != len(self.spans):
            raise EvidenceError("Not all requested source ranges were read.")
        return self._complete


def hash_image(
    path: str | Path,
    *,
    cancelled: Callable[[], bool],
    on_open: Callable[[int], None],
    on_progress: Callable[[int, int], None],
    capture_ranges: tuple[tuple[int, int], ...] = (),
) -> ImageDigest:
    """Hash once, retaining the prefix and at most four sector-sized ranges."""

    def check_cancelled() -> None:
        if cancelled():
            raise ReadCancelled

    check_cancelled()
    if len(capture_ranges) > 4 or any(
        start < 0 or not 0 < end - start <= _PREFIX_SIZE
        for start, end in capture_ranges
    ):
        raise ValueError("Capture at most four ranges of 1 to 512 bytes each.")
    buffers = [(start, end, bytearray()) for start, end in capture_ranges]

    def capture(offset, block):
        stop = offset + len(block)
        for start, end, buffer in buffers:
            if offset < end and stop > start:
                buffer.extend(block[max(start-offset, 0):min(end, stop)-offset])

    with stable_image(path) as (path, image, size):
        check_cancelled()
        on_open(size)
        result = hash_stream(path, image, size, cancelled=cancelled,
                             on_progress=on_progress, on_block=capture if buffers else None)
    check_cancelled()
    return replace(result, captures=tuple((start, bytes(buf)) for start, _, buf in buffers))
