"""B02–B08. Independently constructed sectors and known byte coordinates."""

import unittest

from src.fat32 import parse_fat32_bpb
from src.mbr import VerifiedPartition


SAMPLE = VerifiedPartition("a" * 64, 67108864, 1, 1048576, 67108864)


def boot(**changes):
    # Explicit fixture offsets. No formula or table from the implementation.
    fields = {
        "bps": (11, 2, 512), "spc": (13, 1, 1), "reserved": (14, 2, 32),
        "copies": (16, 1, 2), "root_entries": (17, 2, 0), "small_total": (19, 2, 0),
        "small_fat": (22, 2, 0), "hidden": (28, 4, 2048), "total": (32, 4, 129024),
        "fat": (36, 4, 1008), "flags": (40, 2, 0), "version": (42, 2, 0),
        "root": (44, 4, 2), "info": (48, 2, 1), "backup": (50, 2, 6),
    }
    buf = bytearray(512)
    for name, (offset, length, default) in fields.items():
        buf[offset:offset + length] = changes.pop(name, default).to_bytes(length, "little")
    assert not changes
    buf[82:90] = b"FAT32   "
    buf[510:] = b"\x55\xaa"
    return bytes(buf)


class Fat32Test(unittest.TestCase):
    def reject(self, data, part=SAMPLE, status="Invalid BPB"):
        result = parse_fat32_bpb(data, part)
        self.assertIsNone(result.layout)
        self.assertEqual(result.status, status)
        self.assertTrue(result.diagnostics)
        return result

    def test_b02_nondefault_root_single_fat_and_tails(self):
        part = VerifiedPartition("b" * 64, 72025088, 3, 32256, 72025088)
        data = boot(spc=2, reserved=8, copies=1, hidden=63, total=140609, fat=600,
                    root=5, backup=0)
        result = parse_fat32_bpb(data, part)
        self.assertEqual(result.diagnostics, ())
        info = result.layout
        self.assertEqual(info.source, part)
        self.assertEqual(info.fat_ranges, ((36352, 343552),))
        self.assertEqual(info.cluster_count, 70000)
        self.assertEqual(info.cluster_size, 1024)
        self.assertEqual(info.data_start, 343552)
        self.assertEqual(info.root_range, (346624, 347648))
        self.assertEqual(info.volume_end, 72024064)
        self.assertEqual(info.volume_end - info.data_end, 512)
        self.assertEqual(part.end - info.volume_end, 1024)
        self.assertEqual(info.cluster_range(70001), (72022528, 72023552))
        for bad in (0, 1, 70002, -1, 1.5):
            with self.subTest(cluster=bad), self.assertRaises(ValueError):
                info.cluster_range(bad)

    def test_b03_short_bad_signature_and_label_alone(self):
        data = boot()
        self.assertFalse(self.reject(data[:511]).fields)
        self.assertFalse(self.reject(data + b"!").fields)
        broken = self.reject(data[:510] + b"\xaa\x55")
        self.assertEqual(len(broken.fields), 17)
        self.assertIn("+510", broken.diagnostics[0])
        self.reject(bytes(82) + data[82:])
        alternate = parse_fat32_bpb(data[:82] + b"FAT16   " + data[90:], SAMPLE)
        self.assertEqual(alternate.status, "FAT32 layout valid")

    def test_b03_source_bounds_and_alignment(self):
        for changes in ({"start": 0}, {"start": 1048577}, {"end": 67108863},
                        {"end": 1048576}, {"image_size": 67108863}):
            with self.subTest(changes=changes):
                self.reject(boot(), SAMPLE._replace(**changes))

    def test_b04_illegal_fields_report_source(self):
        for name, bad in (("bps", 0), ("spc", 0), ("spc", 3), ("reserved", 0),
                          ("copies", 0), ("total", 0), ("fat", 0), ("small_fat", 1),
                          ("root_entries", 32), ("small_total", 123)):
            with self.subTest(name=name, value=bad):
                result = self.reject(boot(**{name: bad}))
                self.assertIn("BPB_", result.diagnostics[0])
                self.assertIn("(+", result.diagnostics[0])

    def test_b04_unsupported_profiles(self):
        for bps in (1024, 2048, 4096):
            self.reject(boot(bps=bps), status="Unsupported sector size")
        self.reject(boot(copies=3), status="Unsupported FAT count")
        self.reject(boot(version=1), status="Unsupported FAT32 version")

    def test_b05_partition_boundary_independent_of_image_size(self):
        part = SAMPLE._replace(image_size=67109376)
        self.assertEqual(parse_fat32_bpb(boot(), part).layout.volume_end, part.end)
        error = self.reject(boot(total=129025), part)
        for message in ("BPB_TotSec32", "67,109,376", "67,108,864"):
            self.assertIn(message, error.diagnostics[0])
        for total in (2047, 2048):
            self.reject(boot(total=total))

    def test_b06_type_boundary(self):
        for total, kind in ((5140, "FAT12"), (5141, "FAT16"), (66580, "FAT16")):
            self.assertIn(kind, self.reject(boot(fat=512, total=total)).diagnostics[0])
        minimum = parse_fat32_bpb(boot(fat=512, total=66581), SAMPLE)
        self.assertEqual(minimum.layout.cluster_count, 65525)

    def test_b07_each_fat_requires_space_for_two_reserved_entries(self):
        error = self.reject(boot(fat=991))
        self.assertIn("126,848", error.diagnostics[0])
        self.assertIn("127,012", error.diagnostics[0])
        # A 512-sector FAT has 65536 entries, so at most 65534 data clusters.
        self.assertIsNotNone(parse_fat32_bpb(boot(fat=512, total=66590), SAMPLE).layout)
        self.reject(boot(fat=512, total=66591))

    def test_b07_cluster_bounds_and_bad_cluster_marker(self):
        for root in (1, 126978, 0xF0000002):
            self.reject(boot(root=root))
        last = parse_fat32_bpb(boot(root=126977), SAMPLE).layout
        self.assertEqual(last.root_range, (67108352, 67108864))
        large = SAMPLE._replace(end=1 << 41, image_size=1 << 41)
        error = self.reject(boot(fat=0x200000, total=0x20000000), large)
        self.assertIn("0x0FFFFFF7", error.diagnostics[0])

    def test_b08_flags_and_warning_only_fields(self):
        for flags, index in ((0, None), (15, None), (0x80, 0), (0x81, 1)):
            result = parse_fat32_bpb(boot(flags=flags), SAMPLE)
            self.assertEqual(result.layout.active_fat, index)
        self.reject(boot(flags=0x82))
        result = parse_fat32_bpb(boot(hidden=4, info=32, backup=33), SAMPLE)
        self.assertEqual(len(result.diagnostics), 3)
        self.assertEqual(result.layout.data_start, 2097152)
        self.assertEqual(result.layout.root_range, (2097152, 2097664))
