"""Plan one contiguous FAT32 candidate and inspect the bytes of a sequential scan."""

from dataclasses import dataclass
from struct import iter_unpack

if __package__:
    from .directory import DirectoryEntry, DirectoryResult, FatEntry
    from .evidence import EvidenceError, ReadCancelled
else:
    from directory import DirectoryEntry, DirectoryResult, FatEntry
    from evidence import EvidenceError, ReadCancelled


@dataclass(frozen=True, slots=True)
class RecoveryPlan:
    directory: DirectoryResult
    entry: DirectoryEntry
    count: int
    start: int
    tables: tuple[tuple[int, int, int], ...]  # table index, byte start, exclusive end

    @property
    def last(self):
        return self.entry.first_cluster + self.count - 1

    @property
    def content(self):
        return self.start, self.start + self.entry.size

    @property
    def footprint(self):
        return self.start, self.start + self.count * self.directory.chain.layout.cluster_size


def plan_recovery(directory, entry, baseline) -> RecoveryPlan:
    """Check the immutable selection and all endpoints before accessing content."""
    chain = directory.chain
    layout = chain.layout
    source = layout.source
    if (source.sha256, source.image_size) != (baseline.sha256, baseline.size):
        raise ValueError("The directory belongs to a different image.")
    if chain.error or not any(row is entry for row in directory.records) or not entry.candidate:
        raise ValueError("Select a deleted short file from this directory.")
    size, first, step = entry.size, entry.first_cluster, layout.cluster_size
    if size <= 0 or step <= 0:
        raise ValueError("The file and cluster sizes must be positive.")
    group, within = divmod(entry.index * 32, step)
    raw = entry.raw
    if (not 0 <= group < len(chain.numbers) or entry.cluster != chain.numbers[group]
            or entry.offset != layout.cluster_range(entry.cluster)[0] + within
            or len(raw) != 32 or raw[0] != 0xE5 or raw[11] & 0xD8):
        raise ValueError("Invalid deleted directory slot.")
    if (int.from_bytes(raw[26:28] + raw[20:22], "little") != first
            or int.from_bytes(raw[28:32], "little") != size):
        raise ValueError("The decoded fields disagree with the selected slot.")

    count = (size + step - 1) // step
    last = first + count - 1
    if not (1 <= count <= layout.cluster_count and
            2 <= first <= last <= layout.cluster_count + 1 and last < 0x0FFFFFF0):
        raise ValueError(f"Cluster range {first}–{last} exceeds the usable data clusters.")
    start = layout.data_start + (first - 2) * step
    stop = start + count * step
    if (entry.first_range != (start, start + step)
            or entry.first_range != layout.cluster_range(first)
            or stop != layout.cluster_range(last)[1]
            or not 0 <= source.start <= layout.data_start <= start < start + size <= stop
            or stop > min(layout.data_end, layout.volume_end, source.end, baseline.size)):
        raise ValueError("Candidate extent exceeds the verified volume or image.")
    for cluster in chain.numbers:
        if first <= cluster <= last:
            raise ValueError(f"Cluster {cluster} overlaps the root directory.")

    tables = []
    active = layout.active_fat
    if active is not None and not 0 <= active < len(layout.fat_ranges):
        raise ValueError("Invalid active FAT index.")
    for i, (base, end) in enumerate(layout.fat_ranges):
        if active is not None and i != active:
            continue
        a, b = base + 4 * first, base + 4 * (last + 1)
        if not source.start <= base <= a < b <= end <= layout.data_start:
            raise ValueError(f"Candidate entries exceed FAT {i + 1}.")
        tables.append((i, a, b))
    if not tables:
        raise ValueError("No FAT available for allocation checks.")
    return RecoveryPlan(directory, entry, count, start, tuple(tables))


@dataclass(slots=True)
class AllocationCheck:
    table: int
    start: int
    end: int
    checked: int = 0
    free: int = 0
    first_nonzero: FatEntry | None = None
    tail: bytes = b""

    @property
    def complete(self):
        return not self.tail and self.checked * 4 == self.end - self.start

    def feed(self, part, first, cancelled):
        data = self.tail + bytes(part)
        aligned = len(data) // 4 * 4
        self.tail = data[aligned:]
        for (word,) in iter_unpack("<I", memoryview(data)[:aligned]):
            if self.checked % 4096 == 0 and cancelled():
                raise ReadCancelled
            if word & 0x0FFFFFFF == 0:
                self.free += 1
            elif self.first_nonzero is None:
                self.first_nonzero = FatEntry(self.table, first + self.checked,
                                             self.start + self.checked * 4,
                                             word.to_bytes(4, "little"))
            self.checked += 1

    def record(self):
        word = self.first_nonzero
        return {
            "fat": self.table + 1, "range": [self.start, self.end],
            "checked": self.checked, "free": self.free, "complete": self.complete,
            "first_nonzero": None if not word else {
                "cluster": word.cluster, "offset": word.offset,
                "raw": word.raw.hex(" ").upper(), "value": word.value,
            },
        }


class RecoveryScan:
    """Read the FATs before data, even if both occur in the same hash block."""

    def __init__(self, plan, cancelled=lambda: False):
        self.plan = plan
        self.cancelled = cancelled
        self.checks = [AllocationCheck(*span) for span in plan.tables]
        self.slot = bytearray()
        self.position = 0
        self.content_bytes = 0

    @property
    def slot_match(self):
        if len(self.slot) == 32:
            return self.slot == self.plan.entry.raw
        return None

    @property
    def rejection(self):
        for check in self.checks:
            word = check.first_nonzero
            if word:
                return f"Cluster not free · Cluster {word.cluster} · {word.describe()}"
        if self.slot_match is False:
            return f"Directory slot changed at byte {self.plan.entry.offset}."
        return ""

    def consume(self, offset, block):
        """Return only the output slice from this block. None means no bytes to write."""
        if self.cancelled():
            raise ReadCancelled
        end = offset + len(block)
        if offset != self.position or end > self.plan.directory.source.image_size:
            raise EvidenceError("Non-sequential or out-of-range image data.")
        self.position = end
        data = memoryview(block)

        def intersection(start, stop):
            left, right = max(start, offset), min(end, stop)
            if left < right:
                return data[left - offset:right - offset]
            return None

        for check in self.checks:
            part = intersection(check.start, check.end)
            if part is not None:
                check.feed(part, self.plan.entry.first_cluster, self.cancelled)
        slot = intersection(*self.plan.entry.byte_range)
        if slot is not None:
            self.slot.extend(slot)
        part = intersection(*self.plan.content)
        if part is None or self.rejection:
            return None
        if not all(c.complete for c in self.checks):
            raise EvidenceError("Incomplete FAT coverage before content.")
        self.content_bytes += len(part)
        return part

    def finish(self):
        if (self.position != self.plan.directory.source.image_size
                or self.slot_match is None or not all(c.complete for c in self.checks)):
            raise EvidenceError("Incomplete image, directory slot or FAT coverage.")
        if not self.rejection and self.content_bytes != self.plan.entry.size:
            raise EvidenceError("Incomplete file content.")
        return self.rejection
