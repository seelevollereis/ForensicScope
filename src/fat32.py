"""Validate a FAT32 boot sector and derive byte ranges. No file access or Qt."""

from dataclasses import dataclass

if __package__:
    from .mbr import SECTOR_SIZE, VerifiedPartition
else:
    from mbr import SECTOR_SIZE, VerifiedPartition


# Names, byte offsets from the VBR, widths. Keep the bytes even on validation failure.
_FIELDS = (
    ("BPB_BytsPerSec", 11, 2), ("BPB_SecPerClus", 13, 1),
    ("BPB_RsvdSecCnt", 14, 2), ("BPB_NumFATs", 16, 1),
    ("BPB_RootEntCnt", 17, 2), ("BPB_TotSec16", 19, 2),
    ("BPB_FATSz16", 22, 2), ("BPB_HiddSec", 28, 4),
    ("BPB_TotSec32", 32, 4), ("BPB_FATSz32", 36, 4),
    ("BPB_ExtFlags", 40, 2), ("BPB_FSVer", 42, 2),
    ("BPB_RootClus", 44, 4), ("BPB_FSInfo", 48, 2),
    ("BPB_BkBootSec", 50, 2), ("BS_FilSysType", 82, 8),
    ("Signature", 510, 2),
)


@dataclass(frozen=True)
class BootField:
    name: str
    offset: int
    raw: bytes
    value: int | str

    @property
    def length(self) -> int:
        return len(self.raw)


@dataclass(frozen=True)
class Fat32Layout:
    source: VerifiedPartition
    volume_end: int
    bytes_per_sector: int
    sectors_per_cluster: int
    cluster_count: int
    fat_ranges: tuple[tuple[int, int], ...]
    active_fat: int | None  # None means mirroring. Otherwise a zero-based index.
    data_start: int
    root_cluster: int

    @property
    def cluster_size(self) -> int:
        return self.bytes_per_sector * self.sectors_per_cluster

    @property
    def data_end(self) -> int:
        return self.data_start + self.cluster_count * self.cluster_size

    def cluster_range(self, cluster: int) -> tuple[int, int]:
        """Map an allocated or free data cluster without following the FAT."""
        if not isinstance(cluster, int) or not 2 <= cluster <= self.cluster_count + 1:
            raise ValueError(f"Cluster {cluster} outside 2..{self.cluster_count + 1}")
        start = self.data_start + (cluster - 2) * self.cluster_size
        return start, start + self.cluster_size

    @property
    def root_range(self) -> tuple[int, int]:
        return self.cluster_range(self.root_cluster)


@dataclass(frozen=True)
class BpbResult:
    status: str
    fields: tuple[BootField, ...] = ()
    diagnostics: tuple[str, ...] = ()
    layout: Fat32Layout | None = None
    rejected_field: BootField | None = None


def _decode(vbr: bytes) -> tuple[BootField, ...]:
    fields = []
    for name, offset, width in _FIELDS:
        raw = bytes(vbr[offset:offset + width])
        if name == "BS_FilSysType":
            value = "".join(chr(b) if 32 <= b < 127 else "." for b in raw).rstrip()
        else:
            value = int.from_bytes(raw, "little")
        fields.append(BootField(name, offset, raw, value))
    return tuple(fields)


def parse_fat32_bpb(vbr: bytes, partition: VerifiedPartition) -> BpbResult:
    """Check a complete VBR against its verified partition, never the image alone."""
    start, end = partition.start, partition.end
    if (not SECTOR_SIZE <= start < start + SECTOR_SIZE <= end <= partition.image_size
            or start % SECTOR_SIZE or end % SECTOR_SIZE):
        return BpbResult("Invalid BPB", diagnostics=(
            f"Partition [{start}, {end}) must be sector-aligned and within "
            f"the {partition.image_size:,} B image, after the MBR.",
        ))
    if len(vbr) != SECTOR_SIZE:
        return BpbResult("Invalid BPB", diagnostics=(
            f"VBR at byte {start}: expected {SECTOR_SIZE} bytes, received {len(vbr)}.",
        ))

    fields = _decode(vbr)
    by_name = {field.name: field for field in fields}
    values = {f.name: f.value for f in fields}

    def reject(name, reason, status="Invalid BPB"):
        field = by_name[name]
        message = f"{name} (+{field.offset}) = {field.value:,}\n{reason}"
        return BpbResult(status, fields, (message,), rejected_field=field)

    if values["Signature"] != 0xAA55:
        return reject("Signature", "Expected 55 AA at offsets 510 and 511.")
    bps = values["BPB_BytsPerSec"]
    spc = values["BPB_SecPerClus"]
    reserved = values["BPB_RsvdSecCnt"]
    copies = values["BPB_NumFATs"]
    total = values["BPB_TotSec32"]
    fat_size = values["BPB_FATSz32"]
    root = values["BPB_RootClus"]

    if bps != SECTOR_SIZE:
        status = "Unsupported sector size" if bps in (1024, 2048, 4096) else "Invalid BPB"
        return reject("BPB_BytsPerSec", "This profile requires 512 bytes per sector.", status)
    if spc not in (1, 2, 4, 8, 16, 32, 64, 128):
        return reject("BPB_SecPerClus", "Expected a power of two from 1 to 128.")
    for name in ("BPB_RsvdSecCnt", "BPB_NumFATs", "BPB_TotSec32", "BPB_FATSz32"):
        if values[name] == 0:
            return reject(name, "Expected a nonzero count.")
    for name in ("BPB_RootEntCnt", "BPB_TotSec16", "BPB_FATSz16"):
        if values[name] != 0:
            return reject(name, "Expected zero for FAT32.")
    if copies > 2:
        return reject("BPB_NumFATs", "Only one or two FATs are supported.", "Unsupported FAT count")
    if values["BPB_FSVer"]:
        return reject("BPB_FSVer", "Expected version 0.0.", "Unsupported FAT32 version")

    first_data = reserved + copies * fat_size
    volume_end = start + total * bps
    if first_data >= total:
        return reject("BPB_TotSec32", f"Must exceed the {first_data:,} sectors before data.")
    if volume_end > end:
        return reject("BPB_TotSec32",
                      f"Volume end {volume_end:,} B exceeds partition end {end:,} B "
                      f"by {volume_end - end:,} B.")

    count = (total - first_data) // spc
    if count < 65525:
        kind = "FAT12" if count < 4085 else "FAT16"
        return reject("BPB_TotSec32", f"{count:,} clusters fall in the {kind} range. "
                      "FAT32 requires at least 65,525.")
    if count + 1 >= 0x0FFFFFF7:
        return reject("BPB_TotSec32", "Highest data cluster must be below 0x0FFFFFF7.")

    capacity = fat_size * bps // 4
    if capacity < count + 2:
        return reject("BPB_FATSz32", f"Each FAT holds {capacity:,} entries. "
                      f"At least {count + 2:,} are required.")
    if not 2 <= root <= count + 1:
        return reject("BPB_RootClus", f"Expected a cluster in 2..{count + 1:,}.")
    flags = values["BPB_ExtFlags"]
    active = (flags & 0x0F) if flags & 0x80 else None
    if active is not None and active >= copies:
        return reject("BPB_ExtFlags", f"Active FAT index {active} must be below {copies}.")

    data_start = start + first_data * bps
    fat_ranges = []
    for i in range(copies):
        lo = start + (reserved + i * fat_size) * bps
        hi = lo + fat_size * bps
        if not start < lo < hi <= data_start < volume_end:
            return reject("BPB_FATSz32", f"FAT {i + 1} falls outside the metadata region.")
        fat_ranges.append((lo, hi))

    warnings = []
    hidden = values["BPB_HiddSec"]
    if hidden != start // SECTOR_SIZE:
        warnings.append(f"BPB_HiddSec (+28) = {hidden}. Using MBR LBA {start // SECTOR_SIZE}.")
    for name in ("BPB_FSInfo", "BPB_BkBootSec"):
        field = by_name[name]
        if field.value >= reserved:
            warnings.append(f"{name} (+{field.offset}) = {field.value} is outside "
                            f"the {reserved} reserved sectors.")

    layout = Fat32Layout(partition, volume_end, bps, spc, count, tuple(fat_ranges),
                         active, data_start, root)
    return BpbResult("FAT32 layout valid", fields, tuple(warnings), layout)
