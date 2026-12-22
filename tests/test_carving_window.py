"""End-to-end F5 controls, session boundaries and F4 independence."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog

from src.main import MainWindow
from src.worker import CarvingWorker
from tests.carving_samples import A1, A3, member, mixed, png
from tests.test_recovery_window import wait_until


class CarvingWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)/"output"
        self.dest.mkdir()
        self.image = self.dest.parent/"source"/"f.img"
        self.image.parent.mkdir()
        self.w = MainWindow()
        self.v = self.w.carving_view
        self.w.show()
        self.w.tabs.setCurrentWidget(self.v)
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.wait()
        self.w.deleteLater()
        self.app.processEvents()

    def wait(self):
        wait_until(lambda: self.w._worker is None)
        self.app.processEvents()

    def load(self, data):
        self.image.write_bytes(data)
        self.w.open_image(self.image)
        self.wait()
        self.assertFalse(self.v.scan_button.isEnabled())
        self.w.verify_button.click()
        self.wait()
        self.assertEqual(self.w._integrity, "Match")
        self.assertTrue(self.v.scan_button.isEnabled())

    def start(self, dest=None):
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(dest or self.dest)):
            self.v.scan_button.click()
        self.assertFalse(self.v.scan_button.isEnabled())
        self.assertFalse(self.v.limit.isEnabled())
        self.assertIsInstance(self.w._worker, CarvingWorker)
        return self.w._worker

    def test_c01_raw_scan_and_controls(self):
        self.assertEqual([self.w.tabs.tabText(i) for i in range(self.w.tabs.count())],
                         ["SHA-256 comparison", "Partition Information", "Volume Information",
                          "Root Directory", "File Carving"])
        self.assertFalse(self.v.scan_button.isEnabled())
        self.load(member(A3, "contiguous.dd"))
        self.assertFalse(self.w.directory_view.read_button.isEnabled())
        self.assertFalse(self.w.directory_view.recover_button.isEnabled())
        for box in self.v.checks.values():
            box.setChecked(False)
        self.assertFalse(self.v.scan_button.isEnabled())
        self.v.checks["PNG"].setChecked(True)
        self.v.limit.setValue(1)
        self.start()
        self.wait()
        self.assertEqual(self.v.report["limits"]["length"], 1 << 20)
        self.assertEqual(self.v.report["formats"], ["PNG"])
        self.assertEqual(self.v.report["outputs"][0]["source_ranges"], [[2048, 4096]])
        self.assertIn("Structure checked", self.v.details.toPlainText())
        previous = self.v.report
        with patch.object(QFileDialog, "getExistingDirectory", return_value=""):
            self.v.scan_button.click()
        self.assertIs(self.v.report, previous)
        self.assertIsNone(self.w._worker)

    def test_c03_root_remains_usable(self):
        self.load(member(A1, "02_working_image.dd"))
        self.w.directory_view.read_button.click()
        self.wait()
        self.w.directory_view.table.selectRow(1)
        self.assertTrue(self.w.directory_view.recover_button.isEnabled())
        directory = self.w.directory_view.result
        self.v.checks["JPEG"].setChecked(False)
        self.v.checks["PNG"].setChecked(False)
        self.start()
        self.wait()
        self.assertEqual(self.v.report["status"], "Completed")
        self.assertIs(self.w.directory_view.result, directory)
        self.assertTrue(self.w.directory_view.recover_button.isEnabled())

    def test_c04_rejection_row(self):
        self.load(png()[:-12])
        self.start()
        self.wait()
        self.assertEqual(self.v.model.rowCount(), 1)
        self.assertEqual(self.v.model.index(0, 2).data(), "")
        self.assertIn("IEND", self.v.details.toPlainText())
        self.assertIn("Saved  0", self.v.summary.text())

    def test_c07_switch_and_select_no_io(self):
        self.load(mixed())
        self.start()
        self.wait()
        with patch("builtins.open", side_effect=AssertionError("unexpected I/O")):
            self.w.tabs.setCurrentIndex(0)
            self.w.tabs.setCurrentIndex(4)
            self.v.table.selectRow(2)
            self.v.details.selectAll()
            self.v.details.copy()
            self.assertIn("Parsed", self.v.details.toPlainText())
            self.assertEqual(self.v.model.index(2, 5).data(), "Saved")

    def test_c09_changed_source(self):
        self.load(png()+b"x")
        baseline = self.w.baseline
        self.image.write_bytes(png()+b"y")
        self.start()
        self.wait()
        self.assertEqual(self.w._integrity, "Mismatch")
        self.assertEqual(self.v.report["outputs"], [])
        self.assertIs(self.w.baseline, baseline)
        self.assertFalse(self.v.scan_button.isEnabled())
        self.image.write_bytes(png()+b"x")
        self.w.verify_again()
        self.wait()
        self.assertTrue(self.v.scan_button.isEnabled())
        self.assertIsNone(self.v.report)

    def test_c09_cancel_queued_result(self):
        self.load(png())
        job = self.start()
        self.assertTrue(job.wait(10000))
        self.w.cancel_button.click()
        self.wait()
        self.assertEqual(self.v.report["status"], "Cancelled")
        self.assertEqual(self.v.report["outputs"], [])
        self.assertTrue(self.v.scan_button.isEnabled())

    def test_c09_late_signal(self):
        self.load(png())
        job = self.start()
        self.w._carving_id = "another session"
        self.wait()
        self.assertIsNone(self.v.report)
        self.assertEqual(job.report["status"], "Cancelled")
        self.assertEqual(job.report["output_count"], 0)

    def test_c09_close_pending(self):
        self.load(png())
        job = self.start()
        self.w.close()
        self.wait()
        self.assertFalse(self.w.isVisible())
        self.assertEqual(job.report["status"], "Cancelled")
        self.assertEqual(job.report["output_count"], 0)

    def test_c09_output_directory_and_plugin(self):
        self.load(png())
        self.start(self.image.parent)
        self.wait()
        self.assertEqual(self.v.report["failure_stage"], "Output setup")
        self.assertIn("outside", self.v.details.toPlainText())
        self.assertEqual(list(self.image.parent.iterdir()), [self.image])
        with patch("src.carving_view.jpeg_available", return_value=False):
            w = MainWindow()
            self.assertFalse(w.carving_view.checks["JPEG"].isEnabled())
            self.assertEqual(w.carving_view.options()[0], ("PNG", "PDF"))
            w.close()
