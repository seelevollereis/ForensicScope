"""Stream boundaries, candidate and cache ceilings, private T4 fixtures."""

from pathlib import Path
from random import Random
from unittest import TestCase
from zipfile import ZipFile

from src.carving import CarvingPlan, CarvingScan
from src.carving_checks import IEND, Limits
from src.evidence import ImageDigest
from src.png_fragments import FragmentOptions
from tests.carving_samples import A3, member, original, png, chunk


def payload(size=2048):
    empty = png(extra=chunk(b"teSt"))
    content = Random(126).randbytes(size - len(empty))
    return png(extra=chunk(b"teSt", content))


def layout(ref, h=4608, y=2048, split=1024, size=8192):
    buf = bytearray(b"\xa5"*size)
    buf[h:h + split] = ref[:split]
    buf[y:y + len(ref) - split] = ref[split:]
    return bytes(buf)


def scan(d, step=1 << 20, *, options=FragmentOptions(), limits=Limits()):
    plan = CarvingPlan(ImageDigest(Path("sample.dd"), len(d), "", ""), ("PNG",), limits, options)
    staged = {}
    job = CarvingScan(plan, lambda row, data: staged.update({row["start"]: bytes(data)}), lambda: None)
    offset = 0
    while offset < len(d):
        k = step or (offset % 7 + 1)
        part = d[offset:offset+k]
        job.consume(offset, part)
        offset += len(part)
    job.finish()
    return job, staged


class FragmentScanTests(TestCase):
    def test_g01_disabled_unchanged(self):
        ref = payload()
        off, staged = scan(layout(ref), options=None)
        self.assertIsNone(off.fragments)
        self.assertEqual(off.history, 11)
        self.assertFalse(staged)
        self.assertNotIn("trials", off.rows[0])
        with self.assertRaises(ValueError):
            CarvingPlan(off.plan.baseline, ("JPEG",), fragments=FragmentOptions())

    def test_g01_contiguous_unaligned_and_over_extent(self):
        for start in (0, 173):
            data = payload(35840)
            job, staged = scan(bytes(start)+data)
            self.assertEqual(staged, {start: data})
            self.assertEqual(job.rows[0]["fragment_status"], "Contiguous")
            self.assertEqual(job.fragments.trials, 0)

    def test_g02_g03_g04_course(self):
        for name, count, h in (("contiguous", 0, 2048), ("ordered", 8, 2048),
                               ("reversed", 11, 4608), ("damaged", 42, 4608)):
            with self.subTest(name=name):
                d = member(A3, name+".dd")
                job, out = scan(d, 509)
                row, = job.rows
                self.assertEqual(row["trial_count"], count)
                self.assertEqual(job.fragments.record()["png_checks"], count+1)
                if name != "damaged":
                    self.assertEqual(out, {h: original("PNG")})
                    self.assertEqual(row["accepted_trial"], count or None)
                else:
                    self.assertFalse(out)
                    self.assertEqual(row["fragment_status"], "Exhausted")
                    self.assertEqual(job.fragments.rejected, {"IDAT": 3, "CRC": 39})
                    self.assertEqual(row["trials"][10]["physical_error_offset"], 3056)
                    self.assertEqual(row["contiguous_check"]["error_offset"], 6640)

    def test_g05_every_short_read_both_orders(self):
        ref = payload(2059)
        for h, y in ((4608, 2048), (2048, 4608)):
            d = layout(ref, h, y)
            baseline = scan(d)[0].rows
            for size in (0, 1, 2, 3, 4, 5, 6, 7, 509, 1027, 3072):
                job, staged = scan(d, size)
                self.assertEqual(staged, {h: ref})
                self.assertEqual(job.rows, baseline)
                self.assertEqual(job.hints["headers"], [h])
                self.assertEqual(job.hints["ends"], [y+1035])
                self.assertEqual(job.fragments.reserved, 0)

    def test_g05_tail_before_head_farther_than_l(self):
        ref = payload()
        h = 4194304
        d = layout(ref, h=h, y=0, size=h+2048)
        job, saved = scan(d, 1023, limits=Limits(length=1 << 20))
        self.assertEqual(saved, {h: ref})
        self.assertEqual(job.rows[0]["source_ranges"], [[h, h+1024], [0, 1024]])
        self.assertLessEqual(job.peak_window, (1 << 20)+1023+11)
        self.assertLessEqual(job.fragments.peak, 65536)

    def test_g06_reverse_adjacency_and_final_partial(self):
        for n in (2048, 2059):
            h = 1024 if n == 2048 else 1536
            data = payload(n)
            job, staged = scan(layout(data, h, 0))
            self.assertEqual(staged, {h: data})
            self.assertEqual(job.rows[0]["end"], n-1024)
            self.assertEqual(job.rows[0]["length"], n)

    def test_g06_both_extents_at_cap(self):
        ref = payload(65536)
        d = layout(ref, 32768, 0, 32768, 65536)
        job, saved = scan(d, 8191)
        self.assertEqual(saved, {32768: ref})
        # The correct x is the last split, but y=0 is first within that split.
        self.assertEqual(job.fragments.trials, 63*64+1)
        broken = bytearray(d)
        broken[1] ^= 1
        failed, out = scan(broken)
        self.assertEqual(failed.fragments.trials, 64*64)
        self.assertEqual(out, {})
        self.assertEqual(scan(d, options=FragmentOptions(max_blocks=63))[1], {})
        self.assertEqual(scan(d, limits=Limits(length=65535))[1], {})

    def test_g07_duplicate_tail(self):
        d = bytearray(member(A3, "reversed.dd"))
        d[:1024] = d[2048:3072]
        job, saved = scan(d)
        self.assertEqual(saved, {4608: original("PNG")})
        self.assertEqual(job.rows[0]["source_ranges"], [[4608, 5632], [0, 1024]])
        self.assertIn("Other joins", job.rows[0]["ambiguity"])

    def test_g07_shared_tail_distinct_heads(self):
        ref = payload()
        d = bytearray(layout(ref))
        d[6144:7168] = ref[:1024]
        job, saved = scan(d)
        self.assertEqual(saved, {4608: ref, 6144: ref})
        self.assertEqual([r["overlaps"] for r in job.rows], [[2], [1]])
        self.assertEqual([r["accepted_trial"] for r in job.rows], [11, 11])

    def test_g07_nested_in_reversed_second_part(self):
        inner = png()
        outer = png(extra=chunk(b"teSt", b"R"*1100 + inner + b"X"*760))
        offset = 2048 + outer.index(inner) - 1024
        job, out = scan(layout(outer))
        self.assertEqual(out, {4608: outer, offset: inner})
        self.assertEqual([r["overlaps"] for r in job.rows], [[2], [1]])

    def test_g07_gap_is_not_overlap(self):
        inner, ref = png(), payload()
        d = bytearray(layout(ref, 2048, 4608))
        d[3260:3260+len(inner)] = inner
        job, saved = scan(d)
        self.assertEqual(saved, {2048: ref, 3260: inner})
        self.assertEqual([r["overlaps"] for r in job.rows], [[], []])
        self.assertEqual(job.passed, 2)

    def test_g08_invalid_layouts(self):
        ref = payload()
        d = bytearray(layout(ref))
        d[3071] ^= 1
        self.assertEqual(scan(d)[0].rows[0]["fragment_status"], "No intact IEND")
        for data in [layout(ref, h=4609), layout(ref, split=1013), layout(ref, y=2049),
                     ref[:512]+bytes(512)+ref[512:1024]+bytes(512)+ref[1024:],
                     layout(ref[1:]), bytes(8192)]:
            self.assertEqual(scan(data)[1], {})
        self.assertEqual(scan(layout(ref, h=4609))[0].rows[0]["fragment_status"], "Unaligned header")
        self.assertEqual(scan(ref[:16]+IEND)[0].rows[0]["fragment_status"], "No eligible boundaries")

    def test_g08_exact_budgets(self):
        d = layout(payload())
        opts = FragmentOptions(cache_bytes=6656, max_pairs=1, max_trials=11)
        job, saved = scan(d, 11, options=opts)
        self.assertEqual(job.fragments.peak, 6656)
        self.assertEqual(len(saved), 1)
        for params, label in [(dict(cache_bytes=6655), "cache"), (dict(max_trials=10), "trial")]:
            job, saved = scan(d, options=FragmentOptions(**params))
            self.assertFalse(saved)
            self.assertIn(label, job.stop["reason"])
            self.assertEqual(job.fragments.reserved, 0)
        two = bytearray(d)
        two[:12] = IEND
        job, _ = scan(two, options=FragmentOptions(max_pairs=1))
        self.assertIn("pair limit", job.stop["reason"])
        job, _ = scan(two, limits=Limits(hints=1))
        self.assertTrue(job.hints["clipped"])
        self.assertIn("hint", job.stop["reason"])

    def test_g10_gap_experiment(self):
        member(A3, "contiguous.dd")  # skip if the private archive is absent
        with ZipFile(A3) as z:
            for gap in (1, 3, 7, 15):
                for variant in ("first_match", "exhausted"):
                    name = next(n for n in z.namelist() if n.endswith(f"/gap_{gap}_{variant}.dd"))
                    job, saved = scan(z.read(name))
                    intact = variant == "first_match"
                    expected = 2*gap+2 if intact else (gap+3)*(gap+2)//2
                    self.assertEqual(job.fragments.trials, expected)
                    self.assertEqual(list(saved.values()), [original("PNG")] if intact else [])
