"""Run the actual worker synchronously against isolated evidence before testing Qt."""

import builtins
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.evidence import ImageDigest, ReadCancelled
from src.recovery import AllocationCheck
from src.recovery_output import RunOutput
from src.worker import RecoveryWorker

if __package__:
    from .test_recovery import volume
else:
    from test_recovery import volume


class RecoveryWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dest = self.root/"results"
        self.dest.mkdir()
        self.image = self.root/"evidence"/"test.dd"
        self.image.parent.mkdir()
        self.d, self.data = volume(size=1025, root=8)
        self.original = bytes(range(256))*4 + b"Q"
        self.data[2048:3073] = self.original

    def job(self, data=None, d=None):
        if d is None:
            d = self.d
        if data is None:
            data = self.data
        self.image.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        layout = d.chain.layout
        layout = replace(layout, source=layout.source._replace(sha256=sha))
        directory = replace(d, chain=replace(d.chain, layout=layout))
        baseline = ImageDigest(self.image, len(data), sha, "2026-12-17T00:00:00+00:00")
        return RecoveryWorker(baseline, directory, directory.records[0], self.dest)

    def complete(self, w, current=True):
        record = w.finalize(current)
        self.assertFalse(w.warning, w.warning)
        path = w.output.published
        self.assertIsNotNone(path, record)
        self.assertEqual(json.loads((path/"run.json").read_text(encoding="utf-8")), record)
        self.assertFalse(w.output.stage.exists())
        self.assertEqual(len(list(path.iterdir())), 1 + record["output_count"])
        self.assertEqual(len(record["outputs"]), record["output_count"])
        self.assertEqual(record["original_comparison"], "Not performed")
        return record

    def test_r03_planning_rejection_no_source_read(self):
        d, data = volume(size=513, first=10)
        w = self.job(data, d)
        with patch("src.worker.stable_image", side_effect=AssertionError("unexpected scan")):
            w.run()
        r = self.complete(w)
        self.assertEqual((r["status"], w.verification), ("Rejected", "Not started"))
        self.assertIsNone(r["image"]["sha256"])
        self.assertEqual(r["image"]["bytes_read"], 0)

    def test_r04_mirrored_conflict_precedes_content(self):
        self.data[1040:1044] = b"\xff\xff\xff\x0f"
        w = self.job()
        with patch.object(RunOutput, "write", side_effect=AssertionError("must not write")):
            w.run()
        r = self.complete(w)
        self.assertEqual((r["status"], w.verification), ("Rejected", "Match"))
        self.assertIn("Cluster not free", r["reason"])
        self.assertEqual(r["fat_checks"][1]["first_nonzero"], {
            "cluster": 4, "offset": 1040, "raw": "FF FF FF 0F", "value": 0x0FFFFFFF})

    def test_r07_one_open_short_blocks_and_late_slot(self):
        w = self.job()
        with patch("src.evidence.open", wraps=builtins.open, create=True) as op, \
                patch("src.evidence.CHUNK_SIZE", 13):
            w.run()
            op.assert_called_once_with(self.image, "rb")
        self.assertFalse(w.output.target.exists())
        r = self.complete(w)
        self.assertTrue(r["entry"]["slot_matches"])
        self.assertEqual((r["image"]["bytes_read"], r["status"]), (len(self.data), "Extracted"))
        self.assertEqual(r["outputs"][0]["source_range"], [2048, 3073])
        self.assertEqual((w.output.target/w.output.file.name).read_bytes(), self.original)
        self.assertEqual(self.image.read_bytes(), self.data)
        self.image.rename(self.image.with_suffix(".closed"))

    def test_r07_io_error_or_early_eof(self):
        for behavior in (OSError("read failed"), b""):
            w = self.job()
            with patch("src.evidence.open", create=True) as op:
                image = op.return_value.__enter__.return_value
                with self.image.open("rb") as valid:
                    image.fileno.return_value = valid.fileno()
                    image.read.side_effect = [self.data[:2580], behavior]
                    w.run()
            r = self.complete(w)
            self.assertEqual((w.verification, r["status"]), ("Not verified", "Failed"))
            self.assertEqual(r["image"]["bytes_read"], 2580)
            self.assertFalse(r["outputs"])

    def test_r08_changed_payload_or_first_excluded_byte(self):
        for index in (2048+1024, 3073):
            changed = bytearray(self.data)
            changed[index] ^= 1
            w = self.job()
            self.image.write_bytes(changed)
            w.run()
            r = self.complete(w)
            self.assertEqual((w.verification, r["output_count"]), ("Mismatch", 0))
            new = self.job(changed)
            new.run()
            r = self.complete(new)
            self.assertEqual((new.verification, r["status"]), ("Match", "Extracted"))
            payload = (new.output.target/new.output.file.name).read_bytes()
            self.assertEqual(payload == self.original, index == 3073)
            self.assertEqual(payload, changed[2048:3073])

    def test_r08_size_change_and_directory_change(self):
        for change in ("size", "slot"):
            w = self.job()
            data = self.data.copy()
            if change == "size":
                data.pop()
            else:
                data[4610] ^= 1
            self.image.write_bytes(data)
            w.run()
            r = self.complete(w)
            self.assertEqual((w.verification, r["output_count"]), ("Mismatch", 0))
            self.assertIs(r["entry"]["slot_matches"], None if change == "size" else False)

    def test_r09_cancel_fat_write_or_readback(self):
        for owner, method, outcome in ((AllocationCheck, "feed", "Not verified"),
                                       (RunOutput, "write", "Not verified"),
                                       (RunOutput, "verify", "Match")):
            w = self.job()
            with patch.object(owner, method, side_effect=ReadCancelled):
                w.run()
            record = self.complete(w)
            self.assertEqual((w.verification, record["status"], record["output_count"]),
                             (outcome, "Cancelled", 0))

    def test_r09_output_error_keeps_valid_digest(self):
        w = self.job()
        with patch.object(RunOutput, "write", side_effect=OSError("No space left")):
            w.run()
        r = self.complete(w)
        self.assertEqual((w.verification, r["status"]), ("Match", "Failed"))
        self.assertEqual(r["failure_stage"], "Output write")
        self.assertIn("No space left", r["reason"])
        self.assertEqual(r["image"]["sha256"], w.baseline.sha256)

    def test_r09_cancel_before_and_after_publication(self):
        w = self.job()
        w.run()
        self.assertTrue(w.ready)
        w.cancelled.set()
        self.assertEqual(self.complete(w)["status"], "Cancelled")
        stale = self.job()
        stale.run()
        self.assertEqual(self.complete(stale, False)["output_count"], 0)
        ok = self.job()
        ok.run()
        r = self.complete(ok)
        ok.cancelled.set()
        self.assertIs(ok.finalize(False), r)
        self.assertTrue((ok.output.target/ok.output.file.name).exists())

    def test_r10_commit_and_manifest_errors(self):
        w = self.job()
        w.run()
        w.output.file.write_bytes(b"changed")
        r = self.complete(w)
        self.assertEqual((r["status"], r["output_count"]), ("Failed", 0))
        w = self.job()
        w.run()
        with patch("src.recovery_output.json.dump", side_effect=OSError("write failure")):
            r = w.finalize(True)
        self.assertFalse(r["outputs"])
        self.assertIn("No run record saved", w.warning)
        self.assertFalse(w.output.target.exists() or w.output.stage.exists())
