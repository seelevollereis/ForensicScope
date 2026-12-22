"""Actual analysis, GUI export controls, stale results, retry, cancellation and shutdown."""

import json
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog

from src.main import MainWindow
from tests.run_report_samples import ReportCase
from tests.test_recovery_window import wait_until
from tests.test_png_fragments_scan import layout, payload


class ReportWindowTests(ReportCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        super().setUp()
        self.w = MainWindow()
        self.w.show()
        self.app.processEvents()
        # The non-native offscreen plugin reports a 1282 px minimum for the
        # existing carving toolbar. The native capture driver tests 1000 x 680.
        if self.app.platformName() == "windows":
            self.assertLessEqual(self.w.width(), 1000)
        for button in (self.w.open_button, self.w.verify_button, self.w.export_button, self.w.cancel_button):
            self.assertTrue(button.isVisible())
            self.assertLess(button.geometry().right(), self.w.width())
        self.assertLessEqual(self.w.height(), 680)
        self.v = self.w.carving_view
        self.assertFalse(self.w.export_button.isEnabled())
        self.image.write_bytes(layout(payload()))
        self.w.open_image(self.image)
        self.wait()
        self.w.verify_button.click()
        self.wait()
        self.assertFalse(self.w.export_button.isEnabled())
        self.w.tabs.setCurrentWidget(self.v)
        self.v.fragments.setChecked(True)

    def wait(self):
        wait_until(lambda: self.w._worker is None)
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        wait_until(lambda: not self.w.isVisible() and not self.w._export_dialog and self.w._worker is None)
        self.w.deleteLater()
        self.app.processEvents()

    def analyze(self):
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.dest)):
            self.v.scan_button.click()
        self.wait()
        self.assertTrue(self.w.export_button.isEnabled())
        self.w.export_button.click()
        self.d = self.w._export_dialog
        self.assertIsNotNone(self.d)
        self.app.processEvents()

    def start(self, dest=None):
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(dest or self.dest)):
            self.d.save.click()
        self.assertIsNotNone(self.d.job)
        self.assertFalse(self.w.open_button.isEnabled())
        self.assertFalse(self.d.save.isEnabled())
        return self.d.job

    def finish(self):
        wait_until(lambda: self.d.job is None)
        self.app.processEvents()
        self.assertEqual(self.d.status.text(), "Export complete", self.d.detail.text())
        return json.loads((self.d.published/"report.json").read_bytes())

    def test_e04_prefilled_join_repeat_and_no_source_reads(self):
        self.analyze()
        self.assertEqual(self.d.trial.value(), 11)
        self.d.include.click()
        r = self.w._latest_run
        before = self.w._integrity, self.w.time_label.text()
        self.w.verify_again()
        self.w.scan_image()
        self.w.read_directory()
        self.assertIsNone(self.w._worker)
        self.assertIs(self.w._latest_run, r)
        for path in (self.image, *r.folder.glob("*.png")):
            path.rename(path.with_name("moved_"+path.name))
        self.start()
        a = self.finish()
        first = self.d.published
        self.assertEqual(a["common"]["findings"]["selected_trial"]["trial"], 11)
        self.d.include.click()
        self.start()
        b = self.finish()
        self.assertIsNone(b["common"]["findings"]["selected_trial"])
        self.assertEqual(a["record"], b["record"])
        self.assertNotEqual(self.d.published, first)
        self.assertTrue((first/"summary.pdf").exists())
        self.assertEqual((self.w._integrity, self.w.time_label.text()), before)

    def test_e06_failed_analysis_is_exportable(self):
        self.image.write_bytes(b"!" + self.image.read_bytes()[1:])
        self.analyze()
        self.assertFalse(self.v.scan_button.isEnabled())
        self.start()
        r = self.finish()
        self.assertEqual(r["record"]["image"]["verification"], "Mismatch")
        self.assertEqual(r["record"]["status"], "Failed")
        self.assertEqual(self.w._integrity, "Mismatch")

    def test_e08_cancel_picker_and_invalidate(self):
        self.analyze()
        old = self.w._latest_run
        with patch.object(QFileDialog, "getExistingDirectory", return_value=""):
            self.d.save.click()
        self.assertIsNone(self.d.job)
        self.d.reject()
        self.w.tabs.setCurrentIndex(0)
        self.assertIs(self.w._latest_run, old)
        self.w.verify_again()
        self.wait()
        self.assertFalse(self.w.export_button.isEnabled())
        self.assertIsNone(self.w._latest_run)

    def test_e08_superseded_dialog(self):
        self.analyze()
        job = self.start()
        self.assertTrue(job.wait(20000))
        self.w._latest_run = None
        wait_until(lambda: self.w._export_dialog is None)
        self.assertEqual(job.decision[0], "Export cancelled")
        self.assertFalse(job.output.target.exists())

    def test_e10_retry_bad_path(self):
        self.analyze()
        self.start(self.image.parent)
        wait_until(lambda: self.d.job is None)
        self.assertEqual(self.d.status.text(), "Export failed")
        self.assertTrue(self.d.save.isEnabled())
        self.start()
        self.finish()

    def test_e10_cancel_pending_submission(self):
        self.analyze()
        job = self.start()
        self.assertTrue(job.wait(20000))
        self.d.cancel.click()
        wait_until(lambda: self.d.job is None)
        self.assertEqual(self.d.status.text(), "Export cancelled")
        self.assertFalse(job.output.target.exists())
        self.assertFalse(job.output.stage.exists())

    def test_e10_close_window_pending(self):
        self.analyze()
        job = self.start()
        self.assertTrue(job.wait(20000))
        self.w.close()
        wait_until(lambda: not self.w.isVisible())
        self.assertFalse(job.output.target.exists())
        self.assertFalse(job.output.stage.exists())
