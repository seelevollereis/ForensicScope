"""Isolated derived-file writes, read-back, cancellation and commit."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.evidence import ReadCancelled
from src.recovery_output import RunOutput, candidate_name, output_root

if __package__:
    from .test_directory import decode, slot
else:
    from test_directory import decode, slot


class OutputTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = base / "evidence" / "source.dd"
        self.root = base / "evidence-other"
        self.root.mkdir()
        self.image.parent.mkdir()
        self.image.write_bytes(b"source")
        self.entry = decode(slot(size=4)).records[0]

    def attempt(self):
        return RunOutput(self.root, self.image, 1, self.entry)

    def test_r09_short_write_and_readback_mismatch(self):
        run = self.attempt()
        run.handle = Mock()
        run.handle.write.return_value = 2
        with self.assertRaisesRegex(OSError, "Short write"):
            run.write(b"test")
        run.close()
        run.write(b"test")
        run.close()
        run.file.write_bytes(b"edit")
        with self.assertRaisesRegex(OSError, "read-back"):
            run.verify(4, lambda: False)
        run.abandon()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_r09_cancel_readback_and_keep_zero_outputs(self):
        run = self.attempt()
        run.write(b"test")
        with self.assertRaises(ReadCancelled):
            run.verify(4, lambda: True)
        path = run.publish({"outputs": [], "status": "Cancelled"})
        self.assertEqual([f.name for f in path.iterdir()], ["run.json"])
        self.assertFalse(json.loads((path/"run.json").read_text())["outputs"])

    def test_r09_change_after_readback(self):
        run = self.attempt()
        run.write(b"test")
        run.verify(4, lambda: False)
        run.file.write_bytes(b"unexpected")
        with self.assertRaisesRegex(OSError, "before commit"):
            run.publish({"outputs": ["x"]})
        self.assertFalse(run.target.exists())
        run.abandon()

    def test_r10_unsafe_output_root_and_literal_short_names(self):
        parent = self.image.parent
        (parent/"nested").mkdir()
        for path in (parent, parent/"nested", self.root/".."/"evidence", self.image):
            with self.assertRaises(ValueError):
                output_root(path, self.image)
        self.assertEqual(output_root(self.root, self.image), self.root.resolve())
        for ext, expected in [(b"EXE","bin"), (b"pdf","pdf"), (b"JPG","jpg"), (b"PNG","png")]:
            entry = decode(slot(b"\xe5BAD    "+ext)).records[0]
            self.assertEqual(candidate_name(1, entry), f"candidate_s1_e2097152.{expected}")

    def test_r10_no_overwrite_or_late_cleanup(self):
        a, b = self.attempt(), self.attempt()
        for run in (a, b):
            run.write(b"te")
            run.write(b"st")
            run.verify(4, lambda: False)
            self.assertEqual(run.digest.hexdigest(), hashlib.sha256(b"test").hexdigest())
            run.publish({"outputs": [run.file.name]})
            run.abandon()
            self.assertEqual((run.target/run.file.name).read_bytes(), b"test")
        self.assertNotEqual(a.target, b.target)
        c = self.attempt()
        c.target = a.target
        with self.assertRaises(FileExistsError):
            c.publish({"outputs":[]})
        c.abandon()
        self.assertEqual((a.target/a.file.name).read_bytes(), b"test")

    def test_r10_record_error_never_publishes(self):
        run = self.attempt()
        run.write(b"test")
        run.verify(4, lambda: False)
        with patch("src.recovery_output.json.dump", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                run.publish({"outputs": [run.file.name]})
        run.abandon()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.image.read_bytes(), b"source")
