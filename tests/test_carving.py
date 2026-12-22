"""Partition-independent scanner tests, including adversarial block boundaries."""

from pathlib import Path
import unittest

from src.carving import CarvingScan, CarvingPlan, Limits
from src.carving_checks import IEND, SIGNATURES
from src.evidence import ImageDigest
from tests.carving_samples import A3, RANGES, chunk, jpeg, member, mixed, original, pdf, png


def scan(data, step=1 << 20, formats=tuple(SIGNATURES), **limits):
    saved = []
    plan = CarvingPlan(ImageDigest(Path("f.dd"), len(data), "", ""), formats, Limits(**limits))
    job = CarvingScan(plan, lambda r, x: saved.append(bytes(x)), lambda: None)
    pos = 0
    while pos < len(data):
        n = step or 1 + pos % 7
        job.consume(pos, data[pos:pos+n])
        pos += n
    job.finish()
    return job, saved


class ScanTests(unittest.TestCase):
    def test_c07_mixed_course(self):
        data = mixed()
        for step in (1048576, 333, 1059250):
            job, saved = scan(data, step)
            self.assertEqual([(r["start"], r["end"]) for r in job.rows], RANGES)
            self.assertEqual(saved, [original(fmt) for fmt in SIGNATURES])
            self.assertEqual(sum(map(len, saved)), 60356)

    def test_c07_every_short_read(self):
        p, j, f = png(), jpeg(), pdf(eol=b"\r\n")
        data = b"X"+p+j+f+bytes(40)
        for step in range(8):
            job, saved = scan(data, step, length=max(len(p), len(j), len(f)))
            self.assertEqual(saved, [p, j, f])
            self.assertEqual([r["overlaps"] for r in job.rows], [[], [], []])
            self.assertEqual(job.hints["headers"], [1])
            self.assertEqual(job.hints["ends"], [1+len(p)])

    def test_c07_tail_across_reads(self):
        x = IEND + png()
        for n in range(1, 13):
            job, _ = scan(x, n)
            self.assertEqual(job.hints["ends"], [12, len(x)])
            self.assertEqual(len(job.rows), 1)

    def test_c08_nested_same_digest(self):
        inner = png()
        outer = png(extra=chunk(b"teSt", inner))
        job, saved = scan(outer+inner, 11)
        self.assertEqual(saved, [outer, inner, inner])
        self.assertEqual([r["overlaps"] for r in job.rows], [[2], [1], []])
        x = pdf()
        self.assertEqual(scan(x+x)[1], [x, x])
        self.assertEqual(scan(jpeg()+inner, formats=("PNG",))[1], [inner])

    def test_c08_individual_and_global(self):
        a = png()
        big = png(extra=chunk(b"teSt"))
        job, saved = scan(big+a+bytes(20), 9, length=len(a))
        self.assertEqual([r["status"] for r in job.rows], ["Limit reached", "Structure checked"])
        self.assertEqual(saved, [a])
        self.assertLessEqual(job.peak_window, len(a)+9+11)
        for limit in ({"candidates": 1}, {"files": 1}, {"total": len(a)}):
            job, _ = scan(a+a, **limit)
            self.assertEqual(job.stop["offset"], len(a))
        job, _ = scan(IEND*3+a, 3, hints=1)
        self.assertTrue(job.hints["clipped"])
        self.assertEqual((job.hints["end_count"], job.stop), (4, None))

    def test_c08_blank_and_flood(self):
        self.assertEqual(scan(bytes(300), 13)[1], [])
        job, _ = scan(SIGNATURES["JPEG"]*4097)
        self.assertEqual((len(job.rows), job.stop["offset"]), (4096, 4096*3))

    def test_c10_endpoints(self):
        for file, h, t in (("contiguous", 2048, 4096), ("ordered", 2048, 5632),
                           ("reversed", 4608, 3072), ("damaged", 4608, 3072)):
            job, saved = scan(member(A3, file+".dd"), 13)
            self.assertEqual((job.hints["headers"], job.hints["ends"]), ([h], [t]))
            self.assertEqual(saved, [original("PNG")] if file == "contiguous" else [])
