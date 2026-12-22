"""Exercise the same UI and background jobs used by the desktop application."""

import hashlib
import json
import shutil
import tempfile
import threading
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from src.evidence import hash_image
from src.main import MainWindow


PROJECT = Path(__file__).resolve().parents[1]
COURSE_ARCHIVE = PROJECT.parent.parent / "assignment1" / "Assignment1_VHD_Experiment_Evidence.zip"


class ImageWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "测试 image.DD"
        self.data = b"A" * (1024 * 1024) + b"last fragment"
        self.path.write_bytes(self.data)
        self.window = MainWindow()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def until(self, predicate, timeout=10000):
        """Run Qt events until a condition is true, with a bounded failure path."""
        if not predicate():
            loop = QEventLoop()
            poll = QTimer(loop)
            poll.timeout.connect(lambda: loop.quit() if predicate() else None)
            poll.start(5)
            limit = QTimer(loop)
            limit.setSingleShot(True)
            limit.timeout.connect(loop.quit)
            limit.start(timeout)
            try:
                loop.exec()
            finally:
                poll.stop()
                limit.stop()
                poll.timeout.disconnect()
                loop.deleteLater()
        self.assertTrue(predicate(), "Timed out waiting for the window")

    def close_window(self):
        self.window.close()
        self.until(lambda: self.window._worker is None and not self.window.isVisible())
        self.window.deleteLater()

    def choose(self, path):
        with patch("src.main.QFileDialog") as dialog:
            dialog.getOpenFileName.return_value = (str(path), "")
            self.window.open_button.click()
            dialog.getOpenFileName.assert_called_once()

    def finish(self, expected):
        w = self.window
        self.until(lambda: w._worker is None)
        self.assertEqual(w.status_label.text(), expected, w.detail_label.text())
        self.assertTrue(w.open_button.isEnabled())
        self.assertFalse(w.cancel_button.isEnabled())
        self.assertEqual(w.verify_button.isEnabled(), w.baseline is not None)

    def test_selection_and_switch(self):
        w = self.window
        self.assertTrue(w.open_button.isEnabled())
        self.assertFalse(w.verify_button.isEnabled())
        self.assertFalse(w.cancel_button.isEnabled())
        self.choose(self.path)
        self.finish("Baseline recorded")
        self.assertEqual(w.name_field.text(), self.path.name)
        self.assertEqual(Path(w.path_field.text()), self.path)
        self.assertEqual(w.access_label.text(), "Read Only")
        self.assertEqual(w.baseline_field.text(), hashlib.sha256(self.data).hexdigest())
        self.assertEqual(w.current_field.text(), "")
        self.assertEqual(w.progress.value(), 100)
        self.assertTrue(w.time_label.text().endswith("+00:00"))
        w.verify_button.click()
        self.finish("Match")
        previous = w.baseline
        self.choose("")
        self.assertIs(w.baseline, previous)
        self.assertEqual(w.current_field.text(), previous.sha256)
        self.assertEqual(w.status_label.text(), "Match")
        other = self.path.with_name("other.img")
        other.write_bytes(b"different")
        self.choose(other)
        self.assertIsNone(w.baseline)
        self.assertEqual(w.baseline_field.text(), "")
        self.assertEqual(w.current_field.text(), "")
        self.finish("Baseline recorded")
        self.assertEqual(w.baseline_field.text(), hashlib.sha256(b"different").hexdigest())
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_full_digests_and_path_are_selectable_at_minimum_size(self):
        w = self.window
        self.choose(self.path)
        self.finish("Baseline recorded")
        w.verify_button.click()
        self.finish("Match")
        w.resize(w.minimumSizeHint())
        self.app.processEvents()
        w.path_field.selectAll()
        self.assertEqual(w.path_field.selectedText(), str(self.path))
        for field in (w.baseline_field, w.current_field):
            field.selectAll()
            self.assertTrue(field.isReadOnly())
            self.assertEqual(field.selectedText(), hashlib.sha256(self.data).hexdigest())
            self.assertGreater(field.width(), field.fontMetrics().horizontalAdvance(field.text()))

    def test_same_size_mutation_restore_and_resize(self):
        w = self.window
        self.choose(self.path)
        self.finish("Baseline recorded")
        baseline = w.baseline
        for data, expected in [
            (self.data, "Match"),
            (b"B" + self.data[1:], "Mismatch"),
            (self.data, "Match"),
            (self.data[:-1], "Mismatch"),
        ]:
            with self.subTest(expected=expected, size=len(data)):
                self.path.write_bytes(data)
                w.verify_button.click()
                self.assertEqual(w.current_field.text(), "")
                self.assertEqual(w.status_label.text(), "Verifying")
                self.finish(expected)
                self.assertIs(w.baseline, baseline)
                self.assertEqual(w.baseline_field.text(), baseline.sha256)
                self.assertEqual(w.current_field.text(), hashlib.sha256(data).hexdigest())

    def test_error_after_match_and_failed_switch(self):
        w = self.window
        self.choose(self.path)
        self.finish("Baseline recorded")
        w.verify_button.click()
        self.finish("Match")
        previous = w.baseline
        self.path.unlink()
        w.verify_button.click()
        self.finish("Not verified")
        self.assertIs(w.baseline, previous)
        self.assertEqual(w.current_field.text(), "")
        self.assertTrue(w.detail_label.text())
        self.path.touch()
        self.choose(self.path)
        self.finish("Not verified")
        self.assertIsNone(w.baseline)
        self.assertFalse(w.baseline_field.text() or w.current_field.text())
        self.assertFalse(w.access_label.text())

    @contextmanager
    def pause_after_first_chunk(self):
        """Hold the worker at a known point while the UI processes user actions."""
        release = threading.Event()

        def controlled_read(path, *, on_progress, **options):
            def report(done, total):
                on_progress(done, total)
                if not release.wait(8):
                    raise TimeoutError("Test did not release the first chunk")
            return hash_image(path, on_progress=report, **options)

        with patch("src.worker.hash_image", controlled_read):
            try:
                yield
            finally:
                release.set()
                self.until(lambda: self.window._worker is None)

    def test_change_during_verification_discards_current_digest(self):
        w = self.window
        self.choose(self.path)
        self.finish("Baseline recorded")
        baseline = w.baseline
        w.verify_button.click()
        self.finish("Match")
        with self.pause_after_first_chunk():
            w.verify_button.click()
            self.until(lambda: 0 < w.progress.value() < 100)
            with self.path.open("ab") as writer:
                writer.write(b"!")
        self.finish("Not verified")
        self.assertIn("changed", w.detail_label.text())
        self.assertIs(w.baseline, baseline)
        self.assertFalse(w.current_field.text())
        # Now that the changed file is stable, the same bytes yield Mismatch.
        w.verify_button.click()
        self.finish("Mismatch")
        self.assertIs(w.baseline, baseline)
        self.assertEqual(w.current_field.text(), hashlib.sha256(self.data + b"!").hexdigest())

    def test_cancel_interrupted_first_read_and_verification(self):
        w = self.window
        with self.pause_after_first_chunk():
            self.choose(self.path)
            self.until(lambda: 0 < w.progress.value() < 100)
            self.assertFalse(w.open_button.isEnabled())
            self.assertFalse(w.verify_button.isEnabled())
            w.cancel_button.click()
        self.finish("Cancelled")
        self.assertIsNone(w.baseline)
        self.choose(self.path)
        self.finish("Baseline recorded")
        baseline = w.baseline
        w.verify_button.click()
        self.finish("Match")
        with self.pause_after_first_chunk():
            w.verify_button.click()
            self.until(lambda: 0 < w.progress.value() < 100)
            self.assertFalse(w.current_field.text())
            w.cancel_button.click()
        self.finish("Cancelled")
        self.assertIs(w.baseline, baseline)
        self.assertFalse(w.current_field.text())
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_cancel_after_read_before_queued_completion(self):
        self.choose(self.path)
        self.assertTrue(self.window._worker.wait(5000))
        self.window.cancel_button.click()
        self.finish("Cancelled")
        self.assertIsNone(self.window.baseline)

    def test_close_during_read(self):
        w = self.window
        handles = []

        def record_open(path, mode):
            handle = open(path, mode)
            handles.append(handle)
            return handle

        with patch("src.evidence.open", record_open, create=True), self.pause_after_first_chunk():
            self.choose(self.path)
            self.until(lambda: 0 < w.progress.value() < 100)
            self.assertEqual(len(handles), 1)
            self.assertFalse(handles[0].closed)
            w.close()
        self.until(lambda: not w.isVisible())
        self.assertIsNone(w._worker)
        self.assertIsNone(w.baseline)
        self.assertTrue(handles[0].closed)

    @unittest.skipUnless(COURSE_ARCHIVE.is_file(), "Optional Assignment 1 archive is absent")
    def test_assignment1_image(self):
        w = self.window
        target = self.path.parent / "02_working_image.dd"
        with zipfile.ZipFile(COURSE_ARCHIVE) as archive:
            expected = json.loads(archive.read("measurements.json"))["working_image_sha256"].lower()
            self.assertEqual(archive.getinfo(target.name).file_size, 67_108_864)
            with archive.open(target.name) as source, target.open("xb") as copy:
                shutil.copyfileobj(source, copy)
        self.choose(target)
        self.finish("Baseline recorded")
        self.assertEqual(w.size_label.text(), "67,108,864 bytes (64 MiB)")
        self.assertEqual(w.access_label.text(), "Read Only")
        self.assertEqual(w.baseline_field.text(), expected)
        self.assertFalse(w.current_field.text())
        w.verify_button.click()
        self.finish("Match")
        self.assertEqual(w.current_field.text(), expected)
        with target.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), expected)
