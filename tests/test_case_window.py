"""Synthetic Qt integration tests for case lifecycle and late callbacks."""
from unittest.mock import patch
from threading import Event
from src.worker import CarvingWorker
from src.report_output import ReportOutput
from src.case_store import open_case
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from src.main import MainWindow
from src.case_store import Case, new_case
from tests.run_report_samples import ReportCase,png
from tests.test_recovery_window import wait_until


class CaseWindow(ReportCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform","offscreen"])

    def setUp(self):
        super().setUp()
        self.w = MainWindow()
        self.s = self.w.cases
        self.w.show()
        self.addCleanup(self.stop)
        self.s.switch(new_case(self.dest, "Course & 08","测试员"),None)
        self.image.write_bytes(png())

    def stop(self):
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            self.w.close()
            wait_until(lambda:not self.w.isVisible() and not self.s.job and not self.w._worker)
            QApplication.processEvents()

    def wait(self):
        wait_until(lambda:not self.s.job and not self.w._worker)
        QApplication.processEvents()

    def ready(self):
        self.w.open_image(self.image)
        self.wait()
        self.assertIsNotNone(self.s.image_id,self.s.message.text())
        self.w.verify_again()
        self.wait()
        self.assertTrue(self.w.carving_view.scan_button.isEnabled())

    def scan(self):
        self.w.scan_image()
        self.wait()
        self.assertIsNotNone(self.w._latest_run,self.s.message.text())
        return self.w._latest_run

    def test_h01_registration_error_retry(self):
        with patch.object(Case,"register",side_effect=OSError("test failure")):
            self.w.open_image(self.image)
            self.wait()
        self.assertFalse(self.s.image_id)
        self.assertFalse(self.w.carving_view.scan_button.isEnabled())
        self.s.register_action.trigger()
        self.wait()
        self.assertIsNotNone(self.s.image_id)

    def test_h01_exact_preview_and_no_overwrite(self):
        from src.case_view import NewCase
        dialog = NewCase(self.w)
        dialog.location.setText(str(self.dest))
        case = new_case(self.dest, "Two", "Test", preview_id=dialog.preview_id)
        try:
            self.assertEqual(str(case.root), dialog.preview.text())
            with self.assertRaises(FileExistsError):
                new_case(self.dest, "Other", "Test", preview_id=dialog.preview_id)
            self.assertEqual(case.info["reference"], "Two")
        finally:
            case.close()
            dialog.deleteLater()

    def test_h04_ignore_late_history_load(self):
        self.ready()
        analysis = self.scan()
        self.s.history_action.trigger()
        self.wait()
        h = self.s.history
        arrived, release = Event(), Event()
        detail = Case.detail

        def pause(case, rid):
            arrived.set()
            release.wait(10)
            return detail(case, rid)

        with patch.object(Case,"detail",pause):
            h.table.selectRow(0)
            try:
                wait_until(arrived.is_set)
                h.reject()
            finally:
                release.set()
            self.wait()
        self.assertIsNone(self.s.history)
        self.assertIsNone(self.w._export_dialog)
        self.assertIs(self.w._latest_run,analysis)
        self.assertTrue(self.w.export_button.isEnabled())

    def test_h03_mismatch_and_reopen(self):
        self.ready()
        first = self.s.image_id
        self.image.write_bytes(png()+b"x")
        a=self.scan()
        self.assertEqual(a.record["image"]["verification"],"Mismatch")
        self.assertEqual(a.binding["image_id"], first)
        self.ready()
        self.assertNotEqual(first,self.s.image_id)
        self.assertEqual(self.s.case.detail(a.record["run_id"])[0].record,a.record)

    def test_h04_case_switch_and_cancel(self):
        self.ready()
        a=self.scan()
        old=self.s.case
        with patch.object(QFileDialog,"getExistingDirectory",return_value=""):
            self.s.open_action.trigger()
        self.assertIs(self.w._latest_run,a)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            self.s.close_action.trigger()
            self.assertIsNone(self.w.baseline)
            with patch.object(QFileDialog,"getExistingDirectory",return_value=str(old.root)):
                self.s.open_action.trigger()
                self.wait()
        self.assertEqual(self.s.case.id,old.id)
        self.assertFalse(self.w._can_scan())
        self.assertIsNone(self.w._latest_run)

    def test_h07_late_save_retry(self):
        self.ready()
        with patch.object(Case,"save",side_effect=OSError("simulated failure")):
            a=self.scan()
        self.assertIn("History not saved",self.s.message.text())
        self.assertFalse(self.w.carving_view.scan_button.isEnabled())
        self.assertTrue(self.w.export_button.isEnabled())
        original=(a.folder/"run.json").read_bytes()
        self.assertEqual(self.s.case.page()[0][0]["history_state"],"Pending")
        self.s.retry_action.trigger()
        self.wait()
        self.assertIsNone(self.s.unsaved)
        self.assertEqual(self.s.case.page()[0][0]["history_state"],"Final")
        self.assertEqual((a.folder/"run.json").read_bytes(),original)
        self.assertIs(self.w._latest_run,a)

    def test_h07_reservation_failure(self):
        self.ready()
        with patch.object(Case,"reserve",side_effect=OSError("locked")):
            self.w.scan_image()
            self.wait()
        self.assertFalse(self.s.case.page()[0])
        self.assertFalse(list((self.s.case.root/"runs").iterdir()))
        self.assertTrue(self.w._can_scan())

    def test_h07_close_while_analysis_active(self):
        self.ready()
        folder = self.s.case.root
        arrived, release = Event(), Event()
        start = CarvingWorker.run

        def pause(job):
            arrived.set()
            release.wait(10)
            start(job)

        with patch.object(CarvingWorker, "run", pause):
            self.w.scan_image()
            try:
                wait_until(arrived.is_set)
                self.w.close()
                self.assertTrue(self.w.isVisible())
            finally:
                release.set()
            wait_until(lambda: not self.w.isVisible())
        case = open_case(folder)
        try:
            row, = case.page()[0]
            self.assertEqual(row["history_state"], "Final")
            record = case.detail(row["run_id"])[0].record
            self.assertEqual(record["status"], "Cancelled")
            self.assertEqual(record["output_count"], 0)
        finally:
            case.close()

    def test_h08_close_while_export_writes(self):
        self.ready()
        a = self.scan()
        root = self.s.case.root
        self.s.history_action.trigger()
        self.wait()
        h = self.s.history
        h.table.selectRow(0)
        self.wait()
        h.export.click()
        d = self.w._export_dialog
        arrived, release = Event(), Event()
        write = ReportOutput.write

        def pause(job, *args, **kwargs):
            arrived.set()
            release.wait(10)
            return write(job, *args, **kwargs)

        with patch.object(ReportOutput, "write", pause), patch.object(
                QFileDialog, "getExistingDirectory", return_value=str(root/"exports")):
            d.save.click()
            try:
                wait_until(arrived.is_set)
                self.w.close()
                self.assertTrue(d.job.cancelled.is_set())
            finally:
                release.set()
            wait_until(lambda: not self.w.isVisible())
        self.assertEqual(list((root/"exports").iterdir()), [])
        case = open_case(root)
        try:
            self.assertEqual(case.detail(a.record["run_id"])[0].record, a.record)
        finally:
            case.close()

    def test_h08_history_export_and_late_selection(self):
        self.ready()
        first=self.scan()
        second=self.scan()
        self.s.history_action.trigger()
        self.wait()
        h=self.s.history
        h.table.selectRow(1)
        self.wait()
        self.assertTrue(h.export.isEnabled(),h.details.toPlainText())
        self.assertEqual(h.analysis.record,first.record)
        h.export.click()
        d=self.w._export_dialog
        self.assertTrue(d.reference.isReadOnly())
        with patch.object(QFileDialog,"getExistingDirectory",return_value=str(self.s.case.root/"exports")):
            d.save.click()
            self.assertTrue(d.job.wait(15000))
            h.table.clearSelection()
            wait_until(lambda:self.w._export_dialog is None)
        self.assertFalse(list((self.s.case.root/"exports").iterdir()))
        h.reject()
        self.assertIs(self.w._latest_run,second)
        self.assertTrue(self.w.export_button.isEnabled())
