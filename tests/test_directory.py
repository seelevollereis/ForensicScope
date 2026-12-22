"""Independent FAT words and directory slots for D02–D08."""

import struct
import unittest
from dataclasses import replace

from src.directory import parse_root_directory, plan_root_chain
from src.evidence import EvidenceError, ReadCancelled
from src.fat32 import Fat32Layout
from src.mbr import VerifiedPartition


ONE, TWO, DATA = 1064960, 1581056, 2097152
EOC = 0x0FFFFFFF
LAYOUT = Fat32Layout(VerifiedPartition("e" * 64, 67108864, 1, 1048576, 67108864),
                     67108864, 512, 1, 126976, ((ONE, TWO), (TWO, DATA)), None, DATA, 2)


def slot(name=b"\xe5BC     TXT", attr=32, first=3, size=120):
    raw = bytearray(32)
    raw[:11] = name.ljust(11, b" ")
    raw[11] = attr
    struct.pack_into("<H", raw, 20, first >> 16)
    struct.pack_into("<HI", raw, 26, first & 65535, size)
    assert len(raw) == 32
    return bytes(raw)


def page(*items):
    return b"".join(items).ljust(512, b"\0")


def chain(words, layout=LAYOUT):
    def read(offset, length):
        assert length == 4
        start = TWO if offset >= TWO else ONE
        return struct.pack("<I", words[(offset-start)//4])
    return plan_root_chain(layout, read)


def decode(*items):
    return parse_root_directory(LAYOUT, chain({2: EOC}), {2: page(*items)})


class DirectoryTests(unittest.TestCase):
    def test_d02_nondefault_root_and_single_table(self):
        layout = replace(LAYOUT, root_cluster=5, fat_ranges=((ONE, TWO),))
        plan = chain({5: EOC}, layout)
        self.assertEqual(plan.ranges, ((2098688, 2099200),))
        self.assertEqual([f.offset for f in plan.entries], [1064980])
        result = parse_root_directory(layout, plan, {2: page(slot(b"DECOY")), 5: page(slot())})
        self.assertEqual(result.records[0].name, "?BC.TXT")
        self.assertEqual(result.records[0].offset, 2098688)
        with self.assertRaises(ValueError):
            parse_root_directory(LAYOUT, plan, {5: page(slot())})

    def test_d02_physical_order_differs_from_directory_order(self):
        plan = chain({2: 9, 9: 5, 5: EOC})
        self.assertEqual(plan.numbers, (2, 9, 5))
        self.assertEqual(plan.ranges, ((2097152, 2097664), (2100736, 2101248), (2098688, 2099200)))
        slots = [slot(f"ITEM{i:04}TXT".encode(), first=15+i) for i in range(32)]
        result = parse_root_directory(LAYOUT, plan, {
            2: page(*slots[:16]), 3: page(slot(b"DECOY")), 5: page(slot()), 9: page(*slots[16:])})
        self.assertEqual(len(result.records), 33)
        self.assertEqual([e.index for e in result.records], list(range(33)))
        self.assertEqual(result.records[16].offset, 2100736)
        self.assertEqual(result.records[32].byte_range, (2098688, 2098720))
        self.assertEqual(result.end_offset, 2098720)
        self.assertFalse(any(e.name == "DECOY" for e in result.records))

    def test_d03_end_marker_ends_all_clusters(self):
        self.assertEqual(decode().end_offset, DATA)
        plan = chain({2: 9, 9: EOC})
        result = parse_root_directory(LAYOUT, plan, {
            2: page(slot(), slot(b"LIVE"), bytes(32), slot()), 9: page(slot())})
        self.assertEqual(result.end_offset, 2097216)
        self.assertEqual([r.name for r in result.records], ["?BC.TXT", "LIVE"])
        self.assertEqual(result.candidate_count, 1)

    def test_d03_full_final_cluster(self):
        result = decode(*[slot(f"A{i}".encode()) for i in range(16)])
        self.assertIsNone(result.end_offset)
        self.assertEqual(result.records[-1].byte_range, (2097632, 2097664))

    def test_d04_distinguish_released_slots_and_lfn(self):
        rows = [slot(b"MY LABEL", 8, 0, 0), slot(b"SUB", 16, 8, 0), slot(b"FILE"),
                slot(b"\x41", 0x0F), slot(b"\xe5", 0x0F), slot(b"\xe5DIR", 16, 8, 0),
                slot(attr=0x18), slot(b"\x05X"), slot(b"\xe5", 7), slot(first=2),
                slot(attr=0x80), slot(b"\xe5LABEL", 8, 0, 0)]
        r = decode(*rows)
        self.assertEqual([(x.index, x.offset, x.raw) for x in r.lfn_slots],
                         [(3, 2097248, rows[3]), (4, 2097280, rows[4])])
        self.assertEqual(r.records[0].name, "MY LABEL")
        self.assertEqual([e.index for e in r.records if e.candidate], [8])
        self.assertEqual(r.candidate_count, 1)
        self.assertEqual(r.records[6].name, "?")
        self.assertEqual(r.records[5].name, r"\xE5X")
        self.assertFalse(r.records[5].deleted)
        self.assertTrue(r.records[7].exclusions)
        self.assertEqual(r.records[-1].kind, "Volume label")

    def test_d04_invalid_names_and_collisions(self):
        r = decode(slot(b"\xe5A B"), slot(b"\xe5A/B"), slot(b"..", 16, 0, 0),
                   slot(b"\xe5\x90"), slot(), slot())
        self.assertTrue(all(e.exclusions for e in r.records[:3]))
        self.assertEqual(r.records[3].name, r"?\x90")
        self.assertEqual(r.records[4].name, r.records[5].name)
        self.assertNotEqual(r.records[4].offset, r.records[5].offset)

    def test_d05_first_cluster_and_sizes(self):
        r = decode(slot(first=65539), slot(b"EMPTY", first=0, size=0), slot(first=0),
                   slot(first=126978), slot(first=0xf0000003), slot(size=65011713),
                   slot(size=0, first=0), slot(first=126977))
        self.assertEqual(r.records[0].first_range, (35652096, 35652608))
        self.assertIsNone(r.records[1].first_range)
        self.assertFalse(r.records[1].exclusions)
        self.assertEqual(r.records[4].first_cluster, 0xf0000003)
        self.assertEqual([e.index for e in r.records if e.candidate], [0, 7])
        self.assertEqual(r.records[-1].first_range, (67108352, 67108864))

    def test_d05_time_warnings_are_local(self):
        bad = bytearray(slot())
        struct.pack_into("<BHHH", bad, 13, 201, 0xffff, 0x5d85, 0x5dbf)  # Month 13
        midnight = bytearray(slot())
        struct.pack_into("<HH", midnight, 22, 0, 0x5d85)
        first, second = decode(bad, midnight).records
        self.assertEqual(first.created, "Invalid")
        self.assertEqual(first.accessed, "Invalid")
        self.assertTrue(first.candidate)
        self.assertEqual(len(first.warnings), 3)
        self.assertEqual(second.modified, "2026-12-05 00:00:00")
        self.assertEqual(second.created, "Unknown")
        self.assertFalse(second.warnings)

    def test_d06_cycles_and_illegal_targets(self):
        for words, why in [({2: 2}, "Cycle"), ({2: 9, 9: 2}, "Cycle"), ({2: 0}, "Free"),
                           ({2: 1}, "Reserved"), ({2: 0x0ffffff6}, "Reserved"),
                           ({2: 0x0ffffff7}, "Bad"), ({2: 126978}, "outside")]:
            with self.subTest(words=words):
                plan = chain(words)
                self.assertEqual(plan.error, "Invalid directory chain")
                self.assertIn(why, plan.diagnostic)
                self.assertEqual(len(plan.entries), len(words)*2)
                with self.assertRaises(ValueError):
                    parse_root_directory(LAYOUT, plan, {2: bytes(512)})
        self.assertFalse(chain({2: 0x0ffffff8}).error)

    def test_d06_limit_accepts_exact_eoc(self):
        words = {n: n+1 for n in range(2, 4097)}
        words[4097] = EOC
        full = chain(words)
        self.assertEqual(len(full.numbers), 4096)
        self.assertFalse(full.error)
        words[4097] = 4098
        self.assertEqual(chain(words).error, "Directory limit reached")

    def test_d06_invalid_bounds_prevent_access(self):
        def never(*_):
            self.fail("Out-of-bounds read")
        for layout in (replace(LAYOUT, root_cluster=1),
                       replace(LAYOUT, fat_ranges=((ONE, ONE+11),)),
                       replace(LAYOUT, volume_end=DATA)):
            self.assertEqual(plan_root_chain(layout, never).error, "Invalid directory chain")

    def test_d07_compare_mirrors_or_use_active_fat(self):
        words = {1064968: EOC, 1581064: 9, 1581092: EOC}
        def read(offset, n):
            return words[offset].to_bytes(n, "little")
        conflict = plan_root_chain(LAYOUT, read)
        self.assertEqual(conflict.error, "FAT conflict")
        self.assertIn("1064968", conflict.diagnostic)
        self.assertIn("1581064", conflict.diagnostic)
        for active, expected in [(1, (2, 9)), (0, (2,))]:
            plan = plan_root_chain(replace(LAYOUT, active_fat=active), read)
            self.assertEqual(plan.numbers, expected)
            self.assertEqual({w.table for w in plan.entries}, {active})
        words[1581064] = 0xffffffff
        plan = plan_root_chain(LAYOUT, read)
        self.assertFalse(plan.error)
        self.assertNotEqual(plan.entries[0].raw, plan.entries[1].raw)

    def test_d08_short_reads_and_truncated_buffers(self):
        def short(pos, n):
            return b"\xff\xff\xff\x0f"[pos % 4:pos % 4 + 1]
        self.assertEqual(plan_root_chain(LAYOUT, short).numbers, (2,))
        with self.assertRaises(EvidenceError):
            plan_root_chain(LAYOUT, lambda o, n: b"X" if o % 4 < 3 else b"")
        for tail in (bytes(31), bytes(511), bytes(513)):
            with self.assertRaises(ValueError):
                parse_root_directory(LAYOUT, chain({2: 5, 5: EOC}), {2: page(), 5: tail})

    def test_d10_cooperative_cancel(self):
        with self.assertRaises(ReadCancelled):
            plan_root_chain(LAYOUT, lambda *_: self.fail("cancelled"), lambda: True)
        with self.assertRaises(ReadCancelled):
            parse_root_directory(LAYOUT, chain({2: EOC}), {2: page()}, cancelled=lambda: True)
