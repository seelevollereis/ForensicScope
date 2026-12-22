"""Publication, read-only provenance and failure isolation for combined F5/F6."""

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
from src.png_fragments import FragmentOptions
from src.worker import CarvingWorker
from tests.carving_samples import A3, member, original, png, jpeg, pdf
from tests.test_png_fragments_scan import layout, payload


class FragmentWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.image = root/"source"/"sample.img"
        self.image.parent.mkdir()
        self.dest = root/"results"
        self.dest.mkdir()

    def job(self, data, *, options=FragmentOptions(), **limits):
        self.image.write_bytes(data)
        baseline = ImageDigest(self.image, len(data), sha256(data).hexdigest(), "baseline")
        return CarvingWorker(CarvingPlan(baseline, limits=Limits(**limits), fragments=options), self.dest)

    def check(self, job, state="Completed", verification="Match", current=True):
        r = job.finalize(current)
        self.assertEqual((r["status"], r["image"]["verification"]), (state, verification), r["reason"])
        self.assertIs(job.finalize(False), r)
        self.assertEqual(json.loads((job.output.published/"run.json").read_text(encoding="utf-8")), r)
        actual = set(p.name for p in job.output.published.iterdir()) - {"run.json"}
        self.assertEqual(actual, {o["name"] for o in r["outputs"]})
        if state != "Completed":
            self.assertEqual(r["output_count"], 0)
            self.assertFalse(actual)
        if job.scan:
            self.assertEqual(job.scan.fragments.reserved, 0)
        self.assertFalse(list(self.dest.glob(".pending*")))
        return r

    def test_g03_one_open_and_logical_ranges(self):
        data = member(A3, "reversed.dd")
        job = self.job(data)
        with patch("builtins.open", wraps=builtins.open) as watched:
            job.run()
        self.assertEqual([c.args for c in watched.call_args_list if c.args[0] == self.image],
                         [(self.image, "rb")])
        r = self.check(job)
        self.assertEqual([r[x] for x in ("hit_count", "passed_count", "output_count")], [1, 1, 1])
        entry, = r["outputs"]
        self.assertEqual(entry["source_ranges"], [[4608, 5632], [2048, 3072]])
        file = (job.output.published/entry["name"]).read_bytes()
        self.assertEqual(file, original("PNG"))
        self.assertEqual(file, b"".join(data[a:b] for a, b in entry["source_ranges"]))
        self.assertEqual(r["fragments"]["trial_count"], 11)
        self.assertEqual(entry["sha256"], sha256(file).hexdigest())
        self.assertEqual(self.image.read_bytes(), data)

    def test_g04_full_rejection_history(self):
        job = self.job(member(A3, "damaged.dd"))
        job.run()
        r = self.check(job)
        self.assertEqual(r["outputs"], [])
        self.assertEqual(r["fragments"]["rejected_by_stage"], {"CRC": 39, "IDAT": 3})
        row, = r["candidates"]
        self.assertEqual([a["trial"] for a in row["trials"]], list(range(1, 43)))
        self.assertEqual(row["trials"][10]["details"]["crc_source_ranges"], [[3056, 3060]])
        self.assertEqual(row["contiguous_check"]["details"]["computed_crc"], "DB06FC25")

    def test_g05_stream_partitions_single_open_and_progress(self):
        ref = payload(2059)
        data = layout(ref)
        for step in (1, 7, 509, 1048576):
            with self.subTest(step=step):
                job = self.job(data)
                progress = []
                job.checking_joins.connect(progress.append)
                with patch("src.evidence.CHUNK_SIZE", step), patch("builtins.open", wraps=builtins.open) as log:
                    job.run()
                self.assertEqual([c.args for c in log.call_args_list if c.args[0] == self.image],
                                 [(self.image, "rb")])
                r = self.check(job)
                self.assertEqual(r["png_hints"]["headers"], [4608])
                self.assertEqual(r["png_hints"]["ends"], [3083])
                self.assertEqual(progress, list(range(r["fragments"]["trial_count"] + 1)))
                self.assertEqual((job.output.published/r["outputs"][0]["name"]).read_bytes(), ref)

    def test_g06_reject_bad_source_ranges(self):
        job = self.job(layout(payload()))
        out = CarvingOutput(self.dest, job.plan)
        for ranges in [[[0, 10], [5, 15]], [[0, 10], [10, 20]], [[0, 10], [8190, 8200]],
                       [[512, 512], [0, 20]], [[100, 112], [20, 36]]]:
            row = dict(id=1, format="PNG", start=ranges[0][0], end=ranges[-1][1],
                       length=20, source_ranges=ranges)
            with self.assertRaises(ValueError):
                out.write(row, bytes(20), lambda: None)
        out.abandon()

    def test_g07_mixed_output_batch(self):
        d = layout(payload()) + jpeg() + pdf()
        job = self.job(d)
        job.run()
        r = self.check(job)
        self.assertEqual(r["output_count"], 3)
        self.assertEqual(r["by_status"], {"Reassembled": 1, "Parsed": 1, "Decoded": 1})
        self.assertEqual(r["fragments"]["png_checks"], 12)

    def test_g08_rollback_after_continuous_success(self):
        d = layout(payload()) + png()
        for kwargs in ({"files": 1}, {"total": 2048}, {"options": FragmentOptions(max_trials=10)}):
            job = self.job(d, **kwargs)
            job.run()
            self.assertEqual(len(job.output.files), 1)
            r = self.check(job, "Incomplete")
            self.assertTrue(r["global_stop"])
            self.assertEqual(r["image"]["bytes_read"], len(d))
        job = self.job(d, files=2, total=2048+len(png()))
        job.run()
        self.assertEqual(self.check(job)["output_count"], 2)

    def test_g08_cache_stop_still_hashes_all(self):
        d = layout(payload()) + bytes(2 << 20)
        job = self.job(d, options=FragmentOptions(cache_bytes=128))
        job.run()
        r = self.check(job, "Incomplete")
        self.assertEqual(r["image"]["bytes_read"], len(d))
        self.assertLess(r["bytes_searched"], len(d))
        self.assertEqual(r["fragments"]["trial_count"], 0)

    def test_g09_mismatch_read_error_and_replaced_path(self):
        d = layout(payload())
        for mode in ("mismatch", "short", "replacement"):
            job = self.job(d)
            if mode == "mismatch":
                self.image.write_bytes(b"x"+d[1:])
                job.run()
            elif mode == "short":
                with self.image.open("rb") as f, patch("builtins.open", return_value=f), \
                        patch.object(f, "read", side_effect=(d[:512], b"")):
                    job.run()
            else:
                other = self.image.with_name("other.img")
                other.write_bytes(d)
                real = Path.stat
                def stat(p, *args, **kwargs):
                    return real(other if p == self.image and job.read_bytes else p, *args, **kwargs)
                with patch.object(Path, "stat", stat):
                    job.run()
            r = self.check(job, "Failed", "Mismatch" if mode == "mismatch" else "Not verified")
            self.assertEqual(r["fragments"]["trial_count"], 0)
            if mode == "replacement":
                self.assertIn("changed", r["reason"])

    def test_g09_destination_errors_keep_verified_source(self):
        for phase in ("write", "verify"):
            job = self.job(layout(payload()))
            with patch.object(CarvingOutput, phase, side_effect=OSError("output full")):
                job.run()
            r = self.check(job, "Failed")
            self.assertIn("Output", r["failure_stage"])
            self.assertEqual(r["passed_count"], 1)
        job = self.job(layout(payload()))
        job.run()
        (job.output.stage/job.output.files[0]["name"]).write_bytes(b"altered")
        self.assertEqual(self.check(job, "Failed")["failure_stage"], "Publication")

    def test_g09_read_and_join_cancellation(self):
        job = self.job(layout(payload()))
        with patch.object(job, "_block", side_effect=ReadCancelled):
            job.run()
        self.check(job, "Cancelled", "Not verified")
        job = self.job(layout(payload()))
        with patch("src.png_fragments.validate", side_effect=ReadCancelled):
            job.run()
        r = self.check(job, "Cancelled")
        self.assertEqual(r["fragments"]["interrupted"], 1)
        self.assertFalse(r["fragments"]["rejected_by_stage"])
        self.assertEqual(r["candidates"][0]["trials"][0]["status"], "Cancelled")

    def test_g09_repeated_and_late_cancel(self):
        previous = []
        for mode in ("ok", "ok", "queued", "stale"):
            job = self.job(layout(payload()))
            job.run()
            if mode == "queued":
                job.cancelled.set()
            r = self.check(job, "Completed" if mode == "ok" else "Cancelled", current=mode != "stale")
            if mode == "ok":
                previous.append(job.output.published/r["outputs"][0]["name"])
        self.assertNotEqual(*previous)
        for f in previous:
            self.assertEqual(f.read_bytes(), payload())
