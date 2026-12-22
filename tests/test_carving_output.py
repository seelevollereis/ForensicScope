import tempfile
from pathlib import Path
import unittest
import json

from src.carving import CarvingPlan
from src.carving_output import CarvingOutput
from src.evidence import ImageDigest


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name)
        self.image = self.parent/"evidence"/"x.dd"
        self.image.parent.mkdir()
        self.image.write_bytes(b"aaa")
        self.plan = CarvingPlan(ImageDigest(self.image, 3, "", ""))
        self.out = CarvingOutput(self.parent, self.plan)
        row = dict(id=1, format="PNG", start=2048, end=2051)
        self.out.write(row, b"abc", lambda: None)
        self.staged = self.out.stage/"png_00000800.png"

    def test_isolation(self):
        child = self.image.parent/"child"
        child.mkdir()
        for folder in (self.image.parent, child, self.image):
            with self.assertRaises(ValueError):
                CarvingOutput(folder, self.plan)

    def test_before_and_after_readback(self):
        self.staged.write_bytes(b"def")
        with self.assertRaises(OSError):
            self.out.verify(lambda: None)
        self.staged.write_bytes(b"abc")
        self.out.verify(lambda: None)
        self.staged.write_bytes(b"abcd")
        with self.assertRaises(OSError):
            self.out.publish({"outputs": self.out.files})
        self.out.publish({"outputs": []})
        self.assertEqual([f.name for f in self.out.target.iterdir()], ["run.json"])
        self.assertEqual(json.loads((self.out.target/"run.json").read_text())["outputs"], [])

    def test_unverified_and_collision(self):
        with self.assertRaises(OSError):
            self.out.publish({"outputs": self.out.files})
        self.out.target.mkdir()
        sentinel = self.out.target/"old"
        sentinel.write_bytes(b"x")
        with self.assertRaises(FileExistsError):
            self.out.publish({"outputs": []})
        self.out.abandon()
        self.assertEqual(sentinel.read_bytes(), b"x")
        self.assertFalse(self.out.stage.exists())

    def test_unexpected_file_not_published(self):
        self.out.verify(lambda: None)
        (self.out.stage/"untracked").write_bytes(b"extra")
        with self.assertRaises(OSError):
            self.out.publish({"outputs": self.out.files})
        self.assertFalse(self.out.target.exists())
