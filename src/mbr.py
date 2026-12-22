"""Examine a legacy MBR from the same data stream as the evidence hash."""

from dataclasses import dataclass
from itertools import combinations
from struct import Struct
from typing import NamedTuple


SECTOR_SIZE = 512  # Project assumption, not detected from the image.
TABLE_OFFSET = 446
_RECORD = Struct("<B3xB3xII")
_FAT32_TYPES = (0x0B, 0x0C)


class VerifiedPartition(NamedTuple):
    """A selected byte range tied to a verified image, independent of Qt."""
    sha256: str
    image_size: int
    slot: int
    start: int
    end: int


@dataclass(frozen=True)
class Partition:
    slot: int  # Original one-based position, including holes.
    offset: int
    raw: bytes
    boot: int
    type_code: int
    start_lba: int
    sectors: int

    @property
    def start(self) -> int:
        return self.start_lba * SECTOR_SIZE

    @property
    def length(self) -> int:
        return self.sectors * SECTOR_SIZE

    @property
    def end(self) -> int:
        """Exclusive byte offset relative to the start of the image."""
        return self.start + self.length

    @property
    def byte_range(self) -> str:
        return f"[{self.start}, {self.end})"


@dataclass(frozen=True)
class MbrResult:
    status: str
    entries: tuple[Partition, ...] = ()
    diagnostics: tuple[str, ...] = ()
    candidate_slots: tuple[int, ...] = ()
    sector_size: int = SECTOR_SIZE


def _decode(prefix: bytes, slot: int) -> Partition:
    offset = TABLE_OFFSET + (slot - 1) * _RECORD.size
    raw = bytes(prefix[offset:offset + _RECORD.size])
    return Partition(slot, offset, raw, *_RECORD.unpack(raw))


def _range_errors(active: tuple[Partition, ...], image_size: int) -> list[str]:
    errors = []
    for entry in active:
        if not entry.start_lba:
            reason = "start LBA is zero"
        elif not entry.sectors:
            reason = "sector count is zero"
        elif entry.end > image_size:
            reason = "end exceeds image"
        else:
            continue
        errors.append(
            f"Slot {entry.slot}: {reason}. Declared {entry.byte_range} B, "
            f"image {image_size:,} B."
        )
    if not errors:
        for left, right in combinations(active, 2):
            if max(left.start, right.start) < min(left.end, right.end):
                errors.append(
                    f"Slots {left.slot} and {right.slot} overlap: "
                    f"{left.byte_range} and {right.byte_range} B."
                )
    return errors


def parse_mbr(prefix: bytes, image_size: int) -> MbrResult:
    """Decode all slots before allowing any one of them to be used."""
    if image_size < SECTOR_SIZE or len(prefix) < SECTOR_SIZE:
        return MbrResult("Image too short", diagnostics=("The first sector is incomplete.",))
    if prefix[510:512] != b"\x55\xaa":
        found = prefix[510:512].hex(" ").upper()
        return MbrResult("No MBR signature", diagnostics=(
            f"Bytes 510 and 511 are {found}. Expected 55 AA.",
        ))

    entries = tuple(_decode(prefix, slot) for slot in range(1, 5))
    active = tuple(entry for entry in entries if entry.type_code)
    warnings = []
    for entry in entries:
        if not entry.type_code and any(entry.raw):
            warnings.append(f"Slot {entry.slot}: unused with residual data.")
        if entry.boot not in (0x00, 0x80):
            warnings.append(f"Slot {entry.slot}: unusual boot flag 0x{entry.boot:02X}.")

    if not active:
        return MbrResult("No partitions", entries, tuple(warnings))
    if any(entry.type_code == 0xEE for entry in active):
        reason = "Type 0xEE indicates a possible protective or hybrid MBR."
        return MbrResult("Unsupported layout", entries, (reason, *warnings))

    errors = _range_errors(active, image_size)
    if errors:
        return MbrResult("Invalid layout", entries, (*errors, *warnings))

    candidates = tuple(e.slot for e in active if e.type_code in _FAT32_TYPES)
    status = "Valid MBR" if candidates else "No supported FAT32 partition"
    return MbrResult(status, entries, tuple(warnings), candidates)
