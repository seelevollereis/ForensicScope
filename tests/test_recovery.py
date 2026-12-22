"""F4 geometry and streaming tests independent of Qt and the course ZIP."""

import struct
import unittest
from dataclasses import replace
from types import SimpleNamespace

from src.directory import parse_root_directory
from src.evidence import EvidenceError, ReadCancelled
from src.recovery import RecoveryScan, plan_recovery

if __package__:
    from .test_directory import DATA, EOC, LAYOUT, ONE, TWO, chain, decode, page, slot
else:
    from test_directory import DATA, EOC, LAYOUT, ONE, TWO, chain, decode, page, slot


def plan(d):
    baseline = SimpleNamespace(size=d.source.image_size, sha256=d.source.sha256)
    return plan_recovery(d, d.records[0], baseline)


def volume(size=513, first=3, root=2, *, active=None, single=False, shift=0, step=512):
    # Small, fully controlled stream for the consumer. BPB validation is tested separately.
    tables = ((512+shift, 1024+shift), (1024+shift, 1536+shift))
    start = 1536 + shift
    end = start + 9 * step
    layout = replace(LAYOUT, source=LAYOUT.source._replace(start=shift, end=end, image_size=end),
                     root_cluster=root, cluster_count=9, sectors_per_cluster=step//512,
                     volume_end=end, fat_ranges=tables[:1] if single else tables, data_start=start,
                     active_fat=active)
    from src.directory import plan_root_chain
    root_plan = plan_root_chain(layout, lambda *_: b"\xff\xff\xff\x0f")
    image = bytearray(end)
    raw = slot(first=first, size=size).ljust(step, b"\0")
    loc = start + (root - 2)*step
    image[loc:loc+step] = raw
    for base, _ in layout.fat_ranges:
        struct.pack_into("<I", image, base+root*4, EOC)
    d = parse_root_directory(layout, root_plan, {root: raw}, task_id=11)
    return d, image


def scan(d, image, cuts=()):
    consumer = RecoveryScan(plan(d))
    out = bytearray()
    position = 0
    for end in (*cuts, len(image)):
        out.extend(consumer.consume(position, image[position:end]) or b"")
        position = end
    return consumer, consumer.finish(), out


class RecoveryTests(unittest.TestCase):
    def test_r02_exact_length_and_unallocated_tail(self):
        for n, k in ((1, 1), (511, 1), (512, 1), (513, 2)):
            with self.subTest(size=n):
                d, img = volume(n)
                img[2048:3072] = b"!" * 1024
                img[2048:2048+n] = b"X" * n
                struct.pack_into("<I", img, 512+4*(3+k), EOC)
                s, error, out = scan(d, img)
                self.assertEqual((error, out), ("", b"X"*n))
                self.assertEqual([(f.checked, f.free) for f in s.checks], [(k, k)]*2)
        with self.assertRaises(ValueError):
            plan(decode(slot(size=0, first=0)))

    def test_r03_shifted_volume_last_cluster(self):
        d, _ = volume(1024, first=10, shift=4096, step=1024)
        self.assertEqual(plan(d).content, (13824, 14848))
        for n in (1025, 0xFFFFFFFF):
            with self.assertRaises(ValueError):
                plan(volume(n, first=10, shift=4096, step=1024)[0])

    def test_r03_invalid_geometry_or_table(self):
        d = decode(slot(size=2000))
        for changes in (dict(volume_end=DATA+2000), dict(fat_ranges=((ONE, ONE+24),)),
                        dict(active_fat=2), dict(fat_ranges=()), dict(active_fat=-1)):
            bad = replace(d.chain.layout, **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                plan(replace(d, chain=replace(d.chain, layout=bad)))

    def test_r04_first_middle_last_nonzero(self):
        for c, value in ((3, 4), (4, 0xFFFFFF7), (4, 1), (4, 0xFFFFFF0), (5, EOC)):
            with self.subTest(c=c, value=value):
                d, img = volume(1025)
                struct.pack_into("<I", img, 1024+c*4, value)
                s, error, out = scan(d, img)
                self.assertFalse(out)
                self.assertIn("Cluster not free", error)
                self.assertEqual([f.checked for f in s.checks], [3, 3])
                self.assertEqual([f.free for f in s.checks], [3, 2])
                bad = s.checks[1].first_nonzero
                self.assertEqual((bad.cluster, bad.offset, bad.value), (c, 1024+c*4, value))

    def test_r05_mirrors_or_active_including_zero(self):
        for active, single, accepted in ((None, True, True), (None, False, False),
                                         (0, False, True), (1, False, False)):
            d, img = volume(active=active, single=single)
            struct.pack_into("<I", img, 512+12, 0xF0000000)
            struct.pack_into("<I", img, 1024+12, 0xF0000001)
            s, error, out = scan(d, img)
            self.assertEqual((not error, len(out)), (accepted, 513 if accepted else 0))
            self.assertEqual([f.table for f in s.checks],
                             [0, 1] if active is None and not single else [active or 0])
        d, img = volume()
        struct.pack_into("<I", img, 1024+12, 0xB0000000)
        self.assertFalse(scan(d, img)[1])

    def test_r06_reject_other_snapshot_and_ineligible_row(self):
        d = decode(slot())
        baseline = SimpleNamespace(size=67108864, sha256="e"*64)
        with self.assertRaises(ValueError):
            plan_recovery(d, replace(d.records[0]), baseline)
        with self.assertRaises(ValueError):
            plan_recovery(d, d.records[0], SimpleNamespace(size=1, sha256=baseline.sha256))
        for item in (slot(b"INUSE   ABC"), slot(attr=16), slot(attr=8)):
            with self.assertRaises(ValueError):
                plan(decode(item))

    def test_r06_root_chain_crosses_middle(self):
        d = parse_root_directory(LAYOUT, chain({2: 9, 9: EOC}),
                                 {2: page(slot(first=8, size=1025)), 9: page()})
        with self.assertRaisesRegex(ValueError, "Cluster 9 overlaps"):
            plan(d)

    def test_r07_split_words_slot_and_after_content(self):
        d, img = volume(root=8)
        img[2048:2561] = b"X"*513
        cuts = (525, 526, 527, 1039, 2048, 2049, 2560, 2561, 4609, 4639)
        s, error, out = scan(d, img, cuts)
        self.assertEqual((s.slot_match, error, out), (True, "", b"X"*513))
        img[4609] ^= 1
        s, error, out = scan(d, img, cuts)
        self.assertIn("slot changed", error)
        self.assertFalse(s.slot_match)

    def test_r07_no_missing_duplicate_or_cancelled_bytes(self):
        d, img = volume()
        s = RecoveryScan(plan(d))
        s.consume(0, img[:525])
        with self.assertRaises(EvidenceError):
            s.finish()
        for pos in (524, 526):
            with self.assertRaises(EvidenceError):
                s.consume(pos, img[pos:])
        with self.assertRaises(ReadCancelled):
            RecoveryScan(plan(d), lambda: True).consume(0, img)
