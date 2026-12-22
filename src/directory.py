"""Bounded FAT32 root-directory planning and decoding, independent of paths and Qt."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, time
from struct import Struct

if __package__:
    from .evidence import EvidenceError, ReadCancelled
    from .fat32 import Fat32Layout
else:
    from evidence import EvidenceError, ReadCancelled
    from fat32 import Fat32Layout


MAX_DIRECTORY_BYTES = 2 * 1024 * 1024
_SLOT = Struct("<11sBBB7HI")
_INVALID_CHAIN = "Invalid directory chain"
_FAT_MASK = 0x0FFFFFFF
_FORBIDDEN = b'"+*,./:;<=>?[\\]|'


@dataclass(frozen=True, slots=True)
class FatEntry:
    table: int  # Zero-based
    cluster: int
    offset: int
    raw: bytes

    @property
    def value(self):
        return int.from_bytes(self.raw, "little") & _FAT_MASK

    def describe(self):
        return (f"FAT {self.table + 1}   ·   [{self.offset}, {self.offset + 4}) B"
                f"   ·   {self.raw.hex(' ').upper()}   ·   0x{self.value:08X}")


@dataclass(frozen=True, slots=True)
class RootChain:
    layout: Fat32Layout
    numbers: tuple[int, ...]
    ranges: tuple[tuple[int, int], ...]
    entries: tuple[FatEntry, ...]
    error: str = ""
    diagnostic: str = ""


@dataclass(frozen=True, slots=True)
class Slot:
    index: int
    cluster: int
    offset: int
    raw: bytes

    @property
    def byte_range(self):
        return self.offset, self.offset + _SLOT.size


@dataclass(frozen=True, slots=True)
class DirectoryEntry(Slot):
    kind: str
    deleted: bool
    name: str
    attributes: int
    first_cluster: int
    size: int
    first_range: tuple[int, int] | None
    created: str
    accessed: str
    modified: str
    exclusions: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def first_byte_unknown(self):
        return self.deleted

    @property
    def candidate(self):
        return self.deleted and self.kind == "File" and not self.exclusions

    @property
    def state(self):
        if self.candidate:
            return "Deleted file candidate"
        if self.deleted:
            return "Released"
        return "Check fields" if self.exclusions else "In use"


@dataclass(frozen=True, slots=True)
class DirectoryResult:
    task_id: int
    chain: RootChain
    records: tuple[DirectoryEntry, ...]
    lfn_slots: tuple[Slot, ...]
    end_offset: int | None
    candidate_count: int

    @property
    def source(self):
        return self.chain.layout.source

    @property
    def stop_reason(self):
        return "End of chain" if self.end_offset is None else f"00 at byte {self.end_offset:,}"


def _check(cancelled):
    if cancelled():
        raise ReadCancelled


def _valid_cluster(layout, c):
    return 2 <= c <= layout.cluster_count + 1 and c < 0x0FFFFFF0


def _fat_word(read_at, offset, cancelled):
    buf = bytearray()
    while len(buf) < 4:
        _check(cancelled)
        part = read_at(offset + len(buf), 4 - len(buf))
        if not part or len(buf) + len(part) > 4:
            raise EvidenceError(f"Incomplete FAT entry at byte {offset}.")
        buf.extend(part)
    return bytes(buf)


def plan_root_chain(layout: Fat32Layout, read_at: Callable[[int, int], bytes],
                    cancelled=lambda: False) -> RootChain:
    """Plan from FAT words alone. Keep all consulted words, even on a structural error."""
    numbers, ranges, entries = [], [], []
    seen = set()
    limit = min(layout.cluster_count, MAX_DIRECTORY_BYTES // layout.cluster_size)
    tables = range(len(layout.fat_ranges)) if layout.active_fat is None else (layout.active_fat,)

    def finish(error="", message=""):
        return RootChain(layout, tuple(numbers), tuple(ranges), tuple(entries), error, message)

    c = layout.root_cluster
    if not _valid_cluster(layout, c):
        return finish(_INVALID_CHAIN, f"Invalid root cluster {c}.")
    while True:
        _check(cancelled)
        lo, hi = layout.cluster_range(c)
        if not layout.data_start <= lo < hi <= layout.data_end <= layout.volume_end <= layout.source.end:
            return finish(_INVALID_CHAIN, f"Cluster {c} exceeds the volume.")
        seen.add(c)
        numbers.append(c)
        ranges.append((lo, hi))
        words = []
        for i in tables:
            start, end = layout.fat_ranges[i]
            offset = start + 4 * c
            if not layout.source.start <= start <= offset < offset + 4 <= end <= layout.data_start:
                return finish(_INVALID_CHAIN, f"FAT {i+1} entry for cluster {c} exceeds its table.")
            word = FatEntry(i, c, offset, _fat_word(read_at, offset, cancelled))
            entries.append(word)
            words.append(word)
        target = words[0].value
        if any(word.value != target for word in words[1:]):
            detail = "\n".join(word.describe() for word in words)
            return finish("FAT conflict",
                          f"The mirrored FATs disagree at root directory cluster {c}.\n\n{detail}")
        if target >= 0x0FFFFFF8:
            return finish()
        if target == 0:
            reason = "Free cluster"
        elif target == 1 or 0x0FFFFFF0 <= target <= 0x0FFFFFF6:
            reason = "Reserved value"
        elif target == 0x0FFFFFF7:
            reason = "Bad cluster"
        elif not _valid_cluster(layout, target):
            reason = "Cluster outside the data area"
        elif target in seen:
            reason = "Cycle"
        elif len(numbers) == limit:
            return finish("Directory limit reached",
                          f"Cluster {c} points to {target} beyond {limit:,} clusters.\n{words[0].describe()}")
        else:
            c = target
            continue
        return finish(_INVALID_CHAIN, f"{reason} at cluster {c} → {target}.\n{words[0].describe()}")


def _timestamp(date_word, time_word, label, warnings):
    if not date_word:
        if time_word:
            warnings.append(f"{label} time has no date.")
        return "Unknown"
    try:
        day = date(1980 + (date_word >> 9), (date_word >> 5) & 15, date_word & 31)
        if time_word is None:
            return day.isoformat()
        clock = time(time_word >> 11, (time_word >> 5) & 63, (time_word & 31) * 2)
        return f"{day} {clock}"
    except ValueError:
        warnings.append(f"Invalid {label} date or time.")
        return "Invalid"


def _escaped(raw):
    return "".join(chr(b) if 32 <= b < 127 else f"\\x{b:02X}" for b in raw)


def _short_name(raw, kind, exclusions, warnings):
    # Decide release status from the on-disk byte, before interpreting the 05 escape.
    prefix = ""
    if raw[0] == 0xE5:
        prefix = "?"
    elif raw[0] == 5:
        prefix = r"\xE5"
        warnings.append("Leading 05 encodes E5 in a live name. OEM code page unknown.")
    skip = 1 if prefix else 0
    stem = raw[:8].rstrip(b" ")
    if kind == "Volume label":
        body = raw.rstrip(b" ")[skip:]
        return prefix + _escaped(body)
    suffix = raw[8:].rstrip(b" ")
    known = stem[skip:]
    if not stem or b" " in known + suffix:
        exclusions.append("Empty short name or invalid space padding.")
    elif stem in (b".", b".."):
        exclusions.append("Unexpected dot entry in the root directory.")
    elif any(b < 32 or b == 127 or b in _FORBIDDEN for b in known + suffix):
        exclusions.append("Illegal short-name byte.")
    return prefix + _escaped(known) + ("." + _escaped(suffix) if suffix else "")


def _decode(slot, layout, root_clusters):
    (name, attr, _, fraction, ctime, cdate, access, high, mtime, mdate, low,
     size) = _SLOT.unpack(slot.raw)
    first = (high << 16) | low
    deleted = name[0] == 0xE5
    exclusions, warnings = [], []
    if attr & 0xC0:
        exclusions.append("Reserved attribute bits are set.")
    if (attr & 0x18) == 0x18:
        kind = "Invalid"
        exclusions.append("Both volume and directory bits are set.")
    elif attr & 0x08:
        kind = "Volume label"
        if first or size:
            exclusions.append("A volume label should have zero cluster and size.")
    elif attr & 0x10:
        kind = "Directory"
        if size:
            exclusions.append("A directory should have size zero.")
    else:
        kind = "File"
        if not size:
            if first:
                exclusions.append("Zero length with a nonzero first cluster.")
            elif deleted:
                exclusions.append("Zero-length file. No content to check.")
        if size > layout.data_end - layout.data_start:
            exclusions.append("Size exceeds the entire data area.")

    first_range = None
    if high & 0xF000:
        exclusions.append("The first cluster has nonzero upper four bits.")
    elif kind == "Directory" or (kind == "File" and size):
        if not _valid_cluster(layout, first):
            exclusions.append("First cluster is reserved or out of range.")
        elif first in root_clusters:
            exclusions.append("First cluster overlaps the root directory.")
        else:
            first_range = layout.cluster_range(first)
    display = _short_name(name, kind, exclusions, warnings)
    if fraction > 199:
        warnings.append("Creation subsecond byte exceeds 199.")
    created = _timestamp(cdate, ctime, "creation", warnings)
    accessed = _timestamp(access, None, "access", warnings)
    modified = _timestamp(mdate, mtime, "write", warnings)
    return DirectoryEntry(slot.index, slot.cluster, slot.offset, slot.raw,
                          kind, deleted, display, attr, first, size, first_range,
                          created, accessed, modified, tuple(exclusions), tuple(warnings))


def parse_root_directory(layout: Fat32Layout, plan: RootChain, clusters: Mapping[int, bytes],
                         *, cancelled=lambda: False, task_id=0) -> DirectoryResult:
    """Decode verified buffers in FAT order. A 00 slot ends the entire directory."""
    if (plan.error or plan.layout != layout or not plan.numbers
            or plan.numbers[0] != layout.root_cluster or len(plan.ranges) != len(plan.numbers)):
        raise ValueError("A complete chain for this layout is required.")
    step = layout.cluster_size
    roots = frozenset(plan.numbers)
    if step % _SLOT.size or len(roots) != len(plan.numbers) or len(roots) * step > MAX_DIRECTORY_BYTES:
        raise ValueError("Invalid root directory size or duplicate cluster.")
    # Check even the buffers beyond an early end marker before exposing any rows.
    for c, span in zip(plan.numbers, plan.ranges):
        _check(cancelled)
        if not _valid_cluster(layout, c) or layout.cluster_range(c) != span:
            raise ValueError(f"Invalid range for directory cluster {c}.")
        if c not in clusters or len(clusters[c]) != step:
            raise ValueError(f"Incomplete data for directory cluster {c}.")

    records, lfn_slots = [], []
    candidates = 0
    for j, c in enumerate(plan.numbers):
        data = clusters[c]
        start = plan.ranges[j][0]
        for pos in range(0, step, _SLOT.size):
            _check(cancelled)
            if data[pos] == 0:
                return DirectoryResult(task_id, plan, tuple(records), tuple(lfn_slots),
                                       start + pos, candidates)
            slot = Slot((j * step + pos) // _SLOT.size, c, start + pos,
                        bytes(data[pos:pos + _SLOT.size]))
            if (slot.raw[11] & 0x3F) == 0x0F:
                lfn_slots.append(slot)
                continue
            record = _decode(slot, layout, roots)
            records.append(record)
            candidates += record.candidate
    return DirectoryResult(task_id, plan, tuple(records), tuple(lfn_slots), None, candidates)
