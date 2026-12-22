import builtins
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.carving import CarvingPlan, Limits
from src.carving_output import CarvingOutput
from src.evidence import ImageDigest, ReadCancelled
from src.worker import CarvingWorker
from tests.carving_samples import A1, member, mixed, original, png


class CarvingWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name)/"output"
        self.output.mkdir()
        self.image = self.output.parent/"source"/"x.dd"
        self.image.parent.mkdir()

    def new(self, data, **limits):
        self.image.write_bytes(data)
        image = ImageDigest(self.image, len(data), sha256(data).hexdigest(), "baseline")
        return CarvingWorker(CarvingPlan(image, limits=Limits(**limits)), self.output)

    def done(self, job, state, integrity="Match", current=True):
        report = job.finalize(current)
        self.assertEqual(report["status"], state, report["reason"])
        self.assertEqual(report["image"]["verification"], integrity)
        root = job.output.published
        self.assertEqual(json.loads((root/"run.json").read_text(encoding="utf-8")), report)
        actual = {p.name for p in root.iterdir()} - {"run.json"}
        self.assertEqual(actual, {f["name"] for f in report["outputs"]})
        self.assertEqual(len(actual), report["output_count"])
        if state != "Completed":
            self.assertEqual(actual, set())
        self.assertFalse(list(self.output.glob(".pending*")))
        return report

    def test_c03_course_no_directory(self):
        job = self.new(member(A1, "02_working_image.dd"))
        job.run()
        r = self.done(job, "Completed")
        pdf = next(f for f in r["outputs"] if f["source_ranges"] == [[2097664, 2147360]])
        self.assertEqual((job.output.published/pdf["name"]).read_bytes(), original("PDF"))

    def test_c04_refuse_truncated(self):
        for fmt, n in (("PNG", 12), ("JPEG", 2), ("PDF", 6)):
            job = self.new(original(fmt)[:-n])
            job.run()
            r = self.done(job, "Completed")
            self.assertEqual((r["hit_count"], r["passed_count"], r["outputs"]), (1, 0, []))
            self.assertEqual(r["candidates"][0]["status"], "Truncated")

    def test_c07_one_read_and_repeated_runs(self):
        data = mixed()
        runs = []
        for _ in range(2):
            job = self.new(data)
            with patch("builtins.open", wraps=builtins.open) as op:
                job.run()
            self.assertEqual([c.args for c in op.call_args_list if c.args[0] == self.image],
                             [(self.image, "rb")])
            r = self.done(job, "Completed")
            self.assertEqual(r["image"]["bytes_read"], len(data))
            self.assertEqual(r["bytes_searched"], len(data))
            self.assertEqual(r["output_count"], 3)
            for f in r["outputs"]:
                a, b = f["source_ranges"][0]
                saved = (job.output.published/f["name"]).read_bytes()
                self.assertEqual(saved, data[a:b])
                self.assertEqual(f["sha256"], sha256(saved).hexdigest())
            self.assertIs(job.finalize(True), r)
            runs.append(job.output.published)
        self.assertNotEqual(*runs)
        self.assertTrue(all(p.exists() for p in runs))

    def test_c08_count_size_and_hit_limits(self):
        for limits in (dict(files=1), dict(total=len(png())), dict(candidates=1)):
            data = png()*2 + bytes(1048576)
            job = self.new(data, **limits)
            job.run()
            r = self.done(job, "Incomplete")
            self.assertEqual(r["image"]["bytes_read"], len(data))
            self.assertEqual(r["global_stop"]["offset"], len(png()))
            if "candidates" in limits:
                self.assertLess(r["bytes_searched"], len(data))

    def test_c08_zero(self):
        job = self.new(bytes(42))
        job.run()
        r = self.done(job, "Completed")
        self.assertEqual((r["hit_count"], r["output_count"]), (0, 0))

    def test_c09_changed_or_resized(self):
        for tail in (b"X", b"XX"):
            job = self.new(png()+b"Y")
            self.image.write_bytes(png()+tail)
            job.run()
            r = self.done(job, "Failed", "Mismatch")
            if len(tail) == 2:
                self.assertEqual(r["bytes_searched"], 0)

    def test_c09_short_read(self):
        job = self.new(png())
        with self.image.open("rb") as f:
            read = f.read
            with patch("builtins.open", return_value=f), patch.object(f, "read", side_effect=[read(5), b""]):
                job.run()
        r = self.done(job, "Failed", "Not verified")
        self.assertEqual(r["image"]["bytes_read"], 5)
        self.assertIsNone(r["image"]["sha256"])

    def test_c09_path_identity(self):
        job = self.new(png())
        real = job._block
        def change(offset, data):
            real(offset, data)
            import os
            stat = self.image.stat()
            os.utime(self.image, ns=(stat.st_atime_ns, stat.st_mtime_ns-1_000_000_000))
        with patch.object(job, "_block", side_effect=change):
            job.run()
        r = self.done(job, "Failed", "Not verified")
        self.assertIsNone(r["image"]["sha256"])

    def test_c09_write_readback(self):
        for name in ("write", "verify"):
            job = self.new(png()+bytes(512), length=256)
            with patch.object(CarvingOutput, name, side_effect=OSError("destination failed")):
                job.run()
            r = self.done(job, "Failed")
            self.assertIn("Output", r["failure_stage"])
            self.assertIn("destination", r["reason"])

    def test_c09_cancelled_or_superseded(self):
        for mode in ("read", "verify", "queued", "stale"):
            job = self.new(png())
            if mode == "read":
                with patch.object(job, "_block", side_effect=ReadCancelled):
                    job.run()
            elif mode == "verify":
                with patch.object(CarvingOutput, "verify", side_effect=ReadCancelled):
                    job.run()
            else:
                job.run()
                if mode == "queued":
                    job.cancelled.set()
            self.done(job, "Cancelled", "Not verified" if mode == "read" else "Match", mode != "stale")
