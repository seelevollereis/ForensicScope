"""Test the exported pair and ensure that failed transactions never replace old data."""

from pathlib import Path
import json
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from src.report_output import ExportWorker, ReportOutput, ExportCancelled
from src.run_report import ReportRequest, build_report
from src.report_pdf import render_pdf
from tests.run_report_samples import ReportCase
from tests.carving_samples import png


class OutputTests(ReportCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def prepare(self, request=None):
        job = ExportWorker(request or self.request(), self.dest)
        job.run()
        self.assertTrue(job.ready, job.error)
        return job

    def test_e01_pair_and_idempotent_finalize(self):
        req = self.request()
        job = self.prepare(req)
        self.assertFalse(job.output.target.exists())
        result = job.finalize(True)
        self.assertEqual(result[0], "Export complete", result)
        self.assertEqual(result, job.finalize(False))
        out = job.output.published
        self.assertEqual({p.name for p in out.iterdir()}, {"summary.pdf", "report.json"})
        self.assertEqual(json.loads((out/"report.json").read_bytes()), build_report(req))
        self.assertTrue((out/"summary.pdf").read_bytes().startswith(b"%PDF-"))

    def test_e07_source_removed_after_analysis(self):
        req = self.request()
        self.image.unlink()
        self.image.parent.rmdir()
        job = self.prepare(req)
        self.assertEqual(job.finalize(True)[0], "Export complete")

    def test_e10_missing_font_abandons_pair(self):
        request = self.request()
        job = ExportWorker(request, self.dest)
        with patch("src.report_pdf.QFontMetricsF") as metrics:
            metrics.return_value.inFontUcs4.return_value = False
            job.run()
        state, reason = job.finalize(True)
        self.assertEqual(state, "Export failed")
        self.assertIn("PDF text font", reason)
        self.assertFalse(job.output.stage.exists())
        self.assertFalse(job.output.target.exists())
        self.assertEqual(self.prepare(request).finalize(True)[0], "Export complete")

    def test_e08_protect_history_and_staging(self):
        req = self.request()
        job = self.prepare(req)
        nested = req.analysis.folder/"nested"
        nested.mkdir()
        for folder in [self.image.parent, req.analysis.folder, nested, job.output.stage]:
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                ReportOutput(folder, req)
        job.finalize(True)
        with self.assertRaises(FileExistsError):
            ReportOutput(self.dest, req)
        with self.assertRaises(ValueError):
            ReportOutput(job.output.published, req)

    def test_e09_many_files_and_long_fields(self):
        a = self.carve(png()*128)
        j = build_report(ReportRequest(a, "文档 & <case>", "W"*2000))
        pdf, pages = render_pdf(j["common"])
        self.assertGreater(pages, 4)
        self.assertEqual(j["common"]["counts"]["output_count"], 128)
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))

    def test_e10_cancel_before_work_and_commit(self):
        req = self.request()
        job = ExportWorker(req, self.dest)
        job.cancelled.set()
        job.run()
        self.assertEqual(job.finalize(True)[0], "Export cancelled")
        for current in [True, False]:
            job = self.prepare(req)
            if current:
                job.cancelled.set()
            self.assertEqual(job.finalize(current)[0], "Export cancelled")
            self.assertFalse(job.output.stage.exists())
            self.assertFalse(job.output.target.exists())

    def test_e10_render_or_verify_failure(self):
        for name in ("render_pdf", "ReportOutput.verify"):
            job = ExportWorker(self.request(), self.dest)
            with patch("src.report_output."+name, side_effect=OSError("test failure")):
                job.run()
            self.assertEqual(job.finalize(True)[0], "Export failed")
            self.assertFalse(job.output.stage.exists())
            self.assertFalse(job.output.target.exists())

    def test_e10_cancel_inside_write(self):
        output = ReportOutput(self.dest, self.request())
        def cancel():
            raise ExportCancelled
        with self.assertRaises(ExportCancelled):
            output.write("report.json", b"json", cancel)
        output.abandon()
        self.assertFalse(output.stage.exists())

    def test_e10_detect_changed_staging(self):
        for mode in ("foreign", "changed", "directory"):
            job = self.prepare()
            output = job.output
            if mode == "directory":
                output.stage.rename(self.root/"renamed")
                output.stage.mkdir()
            file = output.stage/("report.json" if mode == "changed" else "keep.txt")
            file.write_bytes(b"other")
            status, reason = job.finalize(True)
            self.assertEqual(status, "Export failed")
            self.assertIn("staging", reason)
            self.assertEqual(file.read_bytes(), b"other")
            self.assertFalse(output.target.exists())

    def test_e10_competing_target(self):
        job = self.prepare()
        target = job.output.target
        target.mkdir()
        (target/"keep.txt").write_bytes(b"existing")
        self.assertEqual(job.finalize(True)[0], "Export failed")
        self.assertFalse(job.output.stage.exists())
        self.assertEqual((target/"keep.txt").read_bytes(), b"existing")

    def test_e10_failed_readback(self):
        req = self.request()
        for method, result in (("report.json", b"{}"), ("summary.pdf", b"%PDF-wrong")):
            job = ExportWorker(req, self.dest)
            old = Path.read_bytes
            with patch.object(Path, "read_bytes", lambda path: result if path.name == method else old(path)):
                job.run()
            self.assertEqual(job.finalize(True)[0], "Export failed")
            self.assertFalse(job.output.stage.exists())
