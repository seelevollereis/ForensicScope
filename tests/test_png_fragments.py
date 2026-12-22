"""The search and its coordinate system, independent of a worker or a window."""

from itertools import product
import unittest

from src.carving_checks import IEND, Limits
from src.png_fragments import FragmentOptions, boundaries, check_join, map_range
from tests.carving_samples import chunk, original, png


class JoinTests(unittest.TestCase):
    def test_g02_forward_order(self):
        pairs = list(boundaries(2048, 5632, 8192, FragmentOptions(), 65536))
        self.assertEqual((len(pairs), pairs[7]), (15, (3072, 4608)))
        self.assertTrue(all(x < y for x, y in pairs))

    def test_g03_reverse_order(self):
        for n, count in ((8192, 42), (8 << 20, 384), (32 << 20, 384), (64 << 20, 384)):
            pairs = list(boundaries(4608, 3072, n, FragmentOptions(), 65536))
            self.assertEqual((len(pairs), pairs[10]), (count, (5632, 2048)))

    def test_g04_physical_crc(self):
        data = bytearray(original("PNG"))
        data[1074] ^= 1
        r = check_join(data, [[4608, 5632], [2048, 3072]], Limits(), lambda: None)
        self.assertEqual((r["stage"], r["logical_error_offset"], r["physical_error_offset"]),
                         ("CRC", 2032, 3056))
        self.assertEqual(r["details"]["crc_source_ranges"], [[3056, 3060]])
        self.assertEqual(r["details"]["computed_crc"], "7A98B0BB")

    def test_g06_exhaustive_geometry_against_definition(self):
        o = FragmentOptions(block=16, max_blocks=3)
        for h, t, length in product(range(0, 113, 16), range(1, 124), (27, 28, 48, 83, 96)):
            want = [(x, y) for x in range(0, 124, 16) for y in range(0, 124, 16)
                    if 0 < x-h <= 48 and 12 <= t-y <= 48 and (x < y or t <= h)
                    and x-h + t-y <= length]
            self.assertEqual(list(boundaries(h, t, 123, o, length)), want, (h, t, length))

    def test_g06_limits_and_adjacency(self):
        o = FragmentOptions()
        pairs = list(boundaries(65536, 65536, 100000, o, 65536))
        self.assertIn((98304, 32768), pairs)
        self.assertNotIn((98816, 32768), pairs)
        self.assertNotIn((98304, 32256), pairs)
        self.assertNotIn((512, 512), boundaries(0, 1024, 2048, o, 2048))
        self.assertEqual(list(boundaries(1, 1024, 2048, o, 2048)), [])
        self.assertEqual(list(boundaries(0, 1036, 1036, o, 524)), [(512, 1024)])
        self.assertEqual(list(boundaries(0, 1036, 1036, o, 523)), [])

    def test_g06_split_field(self):
        ranges = [[4608, 5632], [2048, 3072]]
        self.assertEqual(map_range(ranges, 1022, 1026), [[5630, 5632], [2048, 2050]])
        with self.assertRaises(ValueError):
            map_range(ranges, 2048, 2049)
        # The ancillary block begins at 33, so 981 bytes place its CRC at 1022.
        data = bytearray(png(extra=chunk(b"teSt", bytes(981))))
        data[1024] ^= 1
        r = check_join(data, [[4608, 5632], [2048, 2048+len(data)-1024]], Limits(), lambda: None)
        self.assertEqual(r["details"]["crc_source_ranges"], [[5630, 5632], [2048, 2050]])

    def test_g07_exact_boundary(self):
        ref = original("PNG")
        data = ref[:-12]+chunk(b"teSt", b"Q")+IEND+IEND
        r = check_join(data, [[0, 1024], [2048, 2048+len(data)-1024]], Limits(), lambda: None)
        self.assertEqual((len(data), r["status"], r["logical_error_offset"]),
                         (2073, "Boundary mismatch", 2061))

    def test_g08_insufficient_join_is_exclusive_end(self):
        short = png()[:-12]
        r = check_join(short, [[120, 152], [0, len(short)-32]], Limits(), lambda: None)
        self.assertIsNone(r["physical_error_offset"])
        self.assertEqual(r["exclusive_end"], len(short)-32)
        self.assertIn("this join", r["reason"])
