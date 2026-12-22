"""Independent byte-level fixtures for the Step 3.1 partition checks."""

import unittest

from src.mbr import parse_mbr


def sector(*entries):
    """Build records without using the parser's offset or decoding helpers."""
    header = bytearray(512)
    header[510:] = b"\x55\xaa"
    for slot, type_code, lba, count in entries:
        pos = (446, 462, 478, 494)[slot - 1]
        header[pos + 4] = type_code
        header[pos + 8:pos + 12] = lba.to_bytes(4, "little")
        header[pos + 12:pos + 16] = count.to_bytes(4, "little")
    return header


class MbrTest(unittest.TestCase):
    def test_p02_original_slot_and_little_endian_boundaries(self):
        header = sector((3, 0x0B, 63, 100))
        header[478:482] = b"\x80\x0a\x11\x0b"
        header[483:486] = b"\xab\xcd\xef"
        result = parse_mbr(header, 83456)
        self.assertEqual(result.sector_size, 512)
        self.assertEqual(result.candidate_slots, (3,))
        self.assertEqual([e.offset for e in result.entries], [446, 462, 478, 494])
        entry = result.entries[2]
        self.assertEqual((entry.slot, entry.boot, entry.type_code), (3, 128, 11))
        self.assertEqual((entry.start_lba, entry.sectors), (63, 100))
        self.assertEqual((entry.start, entry.length, entry.end), (32256, 51200, 83456))
        self.assertEqual(entry.raw, bytes(header[478:494]))
        header[478] = 0
        self.assertEqual(entry.raw[0], 0x80)
        self.assertEqual(result.diagnostics, ())

    def test_p03_short_unsigned_and_empty(self):
        backwards = sector((1, 0x0C, 1, 1))
        backwards[510:] = b"\xaa\x55"
        for head, size, status, count in (
            (sector()[:511], 511, "Image too short", 0),
            (backwards, 1024, "No MBR signature", 0),
            (sector(), 512, "No partitions", 4),
        ):
            with self.subTest(status=status):
                result = parse_mbr(head, size)
                self.assertEqual(result.status, status)
                self.assertEqual(len(result.entries), count)
                self.assertFalse(result.candidate_slots)

    def test_p03_residual_and_flag_only_warn(self):
        head = sector((2, 0, 1, 4), (4, 0x0C, 1, 4))
        head[494] = 0x7F
        result = parse_mbr(head, 5 * 512)
        self.assertEqual(result.candidate_slots, (4,))
        warnings = " ".join(result.diagnostics)
        for detail in ("Slot 2", "residual", "Slot 4", "0x7F"):
            self.assertIn(detail, warnings)

    def test_p05_zero_and_out_of_bounds(self):
        for lba, count, reason in (
            (0, 1, "start LBA"),
            (1, 0, "sector count"),
            (1, 10, "end exceeds"),
            (0xFFFFFFFF, 0xFFFFFFFF, "end exceeds"),
        ):
            with self.subTest(lba=lba, count=count):
                result = parse_mbr(sector((4, 0x0B, lba, count)), 5120)
                self.assertEqual(result.status, "Invalid layout")
                self.assertEqual(result.candidate_slots, ())
                self.assertEqual(result.entries[3].end, (lba + count) * 512)
                message = result.diagnostics[0]
                for text in ("Slot 4", reason, "5,120 B", result.entries[3].byte_range):
                    self.assertIn(text, message)

    def test_p05_end_equal_to_size_and_one_byte_over(self):
        head = sector((1, 0x0C, 1, 9))
        self.assertEqual(parse_mbr(head, 5120).candidate_slots, (1,))
        self.assertEqual(parse_mbr(head, 5119).status, "Invalid layout")

    def test_p05_later_invalid_nonfat_entry_blocks_earlier_candidate(self):
        result = parse_mbr(sector((1, 0x0C, 1, 9), (3, 7, 10, 2)), 11 * 512)
        self.assertEqual(result.status, "Invalid layout")
        self.assertFalse(result.candidate_slots)
        self.assertEqual(result.entries[0].type_code, 0x0C)

    def test_p06_adjacency_and_overlap_in_reverse_slot_order(self):
        for other in (0x0B, 0x07):
            with self.subTest(other=other):
                earlier = (4, 0x0C, 1, 4)
                adjacent = parse_mbr(sector((2, other, 5, 2), earlier), 4096)
                expected = (2, 4) if other == 0x0B else (4,)
                self.assertEqual(adjacent.candidate_slots, expected)
                overlap = parse_mbr(sector((2, other, 4, 2), earlier), 4096)
                self.assertEqual(overlap.status, "Invalid layout")
                self.assertIn("Slots 2 and 4 overlap", overlap.diagnostics[0])
                self.assertFalse(overlap.candidate_slots)

    def test_p07_unsupported_and_hybrid_layouts(self):
        other = parse_mbr(sector((3, 0x07, 1, 3)), 2048)
        self.assertEqual(other.status, "No supported FAT32 partition")
        self.assertEqual(other.entries[2].type_code, 7)
        self.assertFalse(other.candidate_slots)
        for more in ((), ((1, 0x0C, 2, 1),)):
            with self.subTest(more=more):
                header = sector((4, 0xEE, 1, 0xFFFFFFFF), *more)
                result = parse_mbr(header, 2048)
                self.assertEqual(result.status, "Unsupported layout")
                self.assertEqual(len(result.entries), 4)
                self.assertFalse(result.candidate_slots)
                self.assertIn("0xEE", result.diagnostics[0])
