"""F6 controls, in-memory diagnostics and last-moment session changes."""

from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog

from src.main import MainWindow
from tests.carving_samples import A3, member
from tests.test_png_fragments_scan import layout, payload
from tests.test_recovery_window import wait_until


class FragmentWindowTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)/"out"
        self.dest.mkdir()
        self.src = self.dest.parent/"evidence"/"image.dd"
        self.src.parent.mkdir()
        self.w = MainWindow()
        self.v = self.w.carving_view
        self.w.resize(1000, 680)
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

    def load(self, data=None):
        self.src.write_bytes(layout(payload()) if data is None else data)
        self.w.open_image(self.src)
        self.wait()
        self.assertFalse(self.v.scan_button.isEnabled())
        self.w.verify_button.click()
        self.wait()
        self.assertEqual(self.w._integrity, "Match")
        self.assertTrue(self.v.scan_button.isEnabled())
        self.assertFalse(self.w.directory_view.read_button.isEnabled())
        self.v.fragments.setChecked(True)

    def start(self):
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.dest)):
            self.v.scan_button.click()
        self.assertIsNotNone(self.w._worker)
        for widget in (*self.v.checks.values(), self.v.limit, self.v.fragments, self.v.scan_button):
            self.assertFalse(widget.isEnabled())
        return self.w._worker

    def test_g01_defaults_freeze_and_cancel_directory(self):
        self.assertFalse(self.v.fragments.isChecked())
        self.assertIsNone(self.v.options()[2])
        self.load()
        self.assertIn("512", self.v.geometry_label.text())
        self.assertIn("64", self.v.geometry_label.text())
        self.v.checks["PNG"].click()
        self.assertFalse(self.v.fragments.isEnabled())
        self.assertFalse(self.v.fragments.isChecked())
        self.v.checks["PNG"].click()
        self.assertTrue(self.v.fragments.isEnabled())
        self.start()
        self.wait()
        prior = self.v.report
        self.assertNotIn("fragments", prior)
        self.assertEqual(prior["outputs"], [])
        self.v.fragments.click()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=""):
            self.v.scan_button.click()
        self.assertIs(self.v.report, prior)
        self.assertIsNone(self.w._worker)
        self.assertFalse(self.v.trial.isVisible())

    def test_g01_options_rechecked_after_folder_selection(self):
        self.load()

        def change_options(*args):
            self.v.fragments.setChecked(False)
            return str(self.dest)

        with patch.object(QFileDialog, "getExistingDirectory", side_effect=change_options):
            self.v.scan_button.click()
        self.assertIsNone(self.w._worker)
        self.assertFalse(list(self.dest.iterdir()))

    def test_g03_saved_and_select_earlier_trial(self):
        self.load()
        self.start()
        self.wait()
        self.assertEqual([self.v.model.index(0, i).data() for i in range(6)],
                         ["PNG", "4608", "3072", "2048", "Reassembled", "Saved"])
        self.assertTrue(self.v.trial.isVisible())
        self.assertEqual(self.v.trial.value(), 11)
        for label in ("[4608, 5632)", "[2048, 3072)", "First valid join 11",
                      "Other joins may also be valid.", "Continuous check"):
            self.assertIn(label, self.v.details.toPlainText())
        with patch("builtins.open", side_effect=AssertionError), patch.object(Path, "open", side_effect=AssertionError):
            self.v.trial.setValue(1)
            self.assertIn("Join 1 ", self.v.details.toPlainText())
            self.v.table.clearSelection()
            self.assertFalse(self.v.trial.isVisible())
            self.v.table.selectRow(0)
            self.assertEqual(self.v.trial.value(), 11)
        self.w.verify_button.click()
        self.wait()
        self.assertIsNone(self.v.report)
        self.assertFalse(self.v.trial.isVisible())

    def test_g04_rejected_trial_and_original_crc(self):
        self.load(member(A3, "damaged.dd"))
        self.start()
        self.wait()
        self.assertEqual(self.v.model.index(0, 5).data(), "Not saved")
        self.assertEqual(self.v.trial.maximum(), 42)
        self.v.trial.setValue(11)
        info = self.v.details.toPlainText()
        for label in ("Exhausted", "IDAT CRC", "[2032, 2036)", "[3056, 3060)", "3BDD3AE2",
                      "7A98B0BB", "Continuous check", "6640", "91C5C099", "DB06FC25"):
            self.assertIn(label, info)
        self.v.trial.setValue(42)
        self.assertIn("Join 42 ", self.v.details.toPlainText())

    def test_g09_late_cancel_and_replaced_id(self):
        self.load()
        for action in ("cancel", "replace"):
            with self.subTest(action=action):
                job = self.start()
                self.assertTrue(job.wait(10000))
                if action == "cancel":
                    self.w.cancel_button.click()
                else:
                    self.w._carving_id = "expired"
                self.wait()
                self.assertEqual(job.report["status"], "Cancelled")
                self.assertEqual(job.report["output_count"], 0)
                self.assertFalse(list(self.dest.rglob("*.png")))
                if action == "replace":
                    self.assertIsNone(self.v.report)

    def test_g09_progress_only_while_current(self):
        self.load()
        with patch.object(self.v, "checking", wraps=self.v.checking) as observed:
            self.start()
            self.wait()
        self.assertEqual([call.args[0] for call in observed.call_args_list], list(range(12)))
        self.assertIn("Completed", self.v.summary.text())
        self.w._checking_joins(99)
        self.assertIn("Completed", self.v.summary.text())

    def test_g09_close_pending(self):
        self.load()
        job = self.start()
        self.assertTrue(job.wait(10000))
        self.w.close()
        self.wait()
        self.assertFalse(self.w.isVisible())
        self.assertEqual(job.report["status"], "Cancelled")
        self.assertEqual(job.report["output_count"], 0)
        self.assertFalse(list(self.dest.rglob("*.png")))
