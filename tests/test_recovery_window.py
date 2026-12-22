"""R01–R10 exercises through the real window. Only native pickers are substituted."""

import hashlib
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QItemSelectionModel, QTimer
from PySide6.QtWidgets import QApplication

from src.main import MainWindow

if __package__:
    from .test_directory import EOC, page, slot
    from .test_directory_window import ARCHIVE, ROOT, sample
else:
    from test_directory import EOC, page, slot
    from test_directory_window import ARCHIVE, ROOT, sample


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def wait_until(predicate):
    if not predicate():
        loop = QEventLoop()
        tick, timeout = QTimer(loop), QTimer(loop)
        tick.timeout.connect(lambda: loop.quit() if predicate() else None)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        tick.start(5)
        timeout.start(20000)
        loop.exec()
        tick.stop()
        timeout.stop()
        loop.deleteLater()
    if not predicate():
        raise AssertionError("Window operation timed out.")


def occupied(path):
    deleted = slot(b"\xe5SB_TESTPDF", size=49696)
    sample(path, mirror={2: EOC, 50: EOC}, pages={ROOT: page(slot(b"DFIR LAB", attr=8,
                                                                  first=0, size=0), deleted)})


class RecoveryWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).parent))
        self.base = Path(folder)
        self.path = self.base/"evidence"/"test.img"
        self.path.parent.mkdir()
        self.root = self.base/"results"
        self.root.mkdir()
        self.w = MainWindow()
        self.v = self.w.directory_view
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def close_window(self):
        self.w.close()
        wait_until(lambda: self.w._worker is None and not self.w.isVisible())
        self.w.deleteLater()

    def finish(self, state="Match"):
        wait_until(lambda: self.w._worker is None)
        self.app.processEvents()
        self.assertEqual(self.w.status_label.text(), state, self.w.detail_label.text())

    def prepare(self):
        self.assertFalse(self.v.recover_button.isEnabled())
        with patch("src.main.QFileDialog.getOpenFileName", return_value=(str(self.path), "")):
            self.w.open_button.click()
        self.finish("Baseline recorded")
        self.w.verify_button.click()
        self.finish()
        self.w.tabs.setCurrentWidget(self.v)
        self.assertFalse(self.v.recover_button.isEnabled())
        self.v.read_button.click()
        self.finish()
        self.assertIsNotNone(self.v.result)
        self.assertTrue(self.v.recover_button.isEnabled())

    def start(self, folder=None):
        self.assertTrue(self.v.recover_button.isEnabled())
        with patch("src.main.QFileDialog.getExistingDirectory",
                   return_value=str(self.root if folder is None else folder)):
            self.v.recover_button.click()
        job = self.w._worker
        if job:
            self.assertTrue(self.w.cancel_button.isEnabled())
            self.assertFalse(self.v.read_button.isEnabled() or self.v.recover_button.isEnabled())
        return job

    def outcome(self, status, state="Match"):
        job = self.start()
        self.assertIsNotNone(job)
        self.finish(state)
        r = self.v.recovery
        self.assertIsNotNone(r, self.v.details.toPlainText())
        self.assertEqual(r["status"], status, r)
        path = self.root / ("run_" + r["run_id"])
        self.assertEqual(json.loads((path/"run.json").read_text(encoding="utf-8")), r)
        self.assertEqual(r["original_comparison"], "Not performed")
        self.assertEqual(len(list(path.iterdir())), 1 + r["output_count"])
        self.assertFalse(list(self.root.glob(".pending_*")))
        return r, path

    @unittest.skipUnless(ARCHIVE.is_file(), "Assignment 1 ZIP unavailable")
    def test_r01_real_extraction_and_independent_comparison(self):
        self.path = self.path.with_name("02_working_image.dd")
        with zipfile.ZipFile(ARCHIVE) as z, z.open(self.path.name) as f, self.path.open("xb") as out:
            shutil.copyfileobj(f, out)
        before = sha(self.path)
        self.prepare()
        self.v.table.selectRow(1)
        r, path = self.outcome("Extracted")
        self.assertEqual(self.v.status.text(), "Extracted (assumed contiguous)")
        self.assertEqual(r["entry"]["range"], [2097184, 2097216])
        self.assertEqual(r["entry"]["short_name"], "?SB_TEST.PDF")
        self.assertTrue(r["entry"]["first_byte_unknown"] and r["entry"]["slot_matches"])
        self.assertEqual([c["range"] for c in r["fat_checks"]],
                         [[1064972, 1065364], [1581068, 1581460]])
        self.assertEqual([(f["checked"], f["free"]) for f in r["fat_checks"]], [(98, 98)]*2)
        self.assertEqual((r["first_cluster"], r["last_cluster"]), (3, 100))
        self.assertEqual(r["cluster_range_bytes"], [2097664, 2147840])
        self.assertEqual(r["output_count"], 1)
        o = r["outputs"][0]
        self.assertEqual(o["source_range"], [2097664, 2147360])
        self.assertEqual(o["name"], "candidate_s1_e2097184.pdf")
        self.assertEqual(o["size"], 49696)
        self.assertEqual(r["image"]["bytes_read"], 67108864)
        self.assertEqual(before, "ae84d39de8977bd80de09b84f84a536dcbdf2652fbf8e8e12f7330db66436ca9")
        self.assertEqual([before]*3, [sha(self.path), r["image"]["baseline_sha256"],
                                     r["image"]["sha256"]])
        with zipfile.ZipFile(ARCHIVE) as z:
            reference = z.read("original/USB_Test.pdf")
        self.assertEqual((path/o["name"]).read_bytes(), reference)
        self.assertEqual(o["sha256"], hashlib.sha256(reference).hexdigest())
        self.assertEqual(o["sha256"], "25dcf3fd421a6cfb18b3886b3703c861c5a9ed5c7bf0c4fa084d0460e91bf8c1")
        for field in ("First character unknown", "Not performed", o["sha256"], str(path)):
            self.assertIn(field, self.v.summary.text() + self.v.details.toPlainText())

    def test_r03_plan_rejection_preserves_previous_check(self):
        sample(self.path, pages={ROOT: page(slot(first=126977, size=513))})
        self.prepare()
        prior = self.w.time_label.text(), self.w.current_field.text()
        r, _ = self.outcome("Rejected")
        self.assertEqual(r["image"]["verification"], "Not started")
        self.assertEqual(prior, (self.w.time_label.text(), self.w.current_field.text()))
        self.assertTrue(self.v.recover_button.isEnabled())

    def test_r04_matching_source_occupied_cluster_no_candidate(self):
        occupied(self.path)
        before = sha(self.path)
        self.prepare()
        r, path = self.outcome("Rejected")
        self.assertEqual(sha(self.path), before)
        self.assertEqual(r["image"]["sha256"], before)
        self.assertFalse(r["outputs"])
        self.assertEqual([p.name for p in path.iterdir()], ["run.json"])
        self.assertEqual(r["fat_checks"][1]["first_nonzero"]["offset"], 1581256)
        for value in ("FAT 2", "Cluster 50", "Cluster not free", "1581256", "FF FF FF 0F"):
            self.assertIn(value, self.v.details.toPlainText())
        self.assertTrue(self.v.recover_button.isEnabled())

    def test_r06_holes_same_name_multiselect_and_picker_change(self):
        sample(self.path, pages={ROOT: page(slot(attr=15), slot(), slot(b"LIVE    BIN"),
                                           slot(attr=15), slot(first=5))})
        self.prepare()
        self.v.table.selectRow(1)
        self.assertFalse(self.v.recover_button.isEnabled())
        self.v.table.selectRow(0)
        flags = QItemSelectionModel.SelectionFlag
        self.v.table.selectionModel().select(self.v.model.index(1, 0), flags.Select | flags.Rows)
        self.assertFalse(self.v.recover_button.isEnabled())
        self.v.table.selectRow(0)

        def switch(*args):
            self.v.table.selectRow(2)
            return str(self.root)

        with patch("src.main.QFileDialog.getExistingDirectory", side_effect=switch):
            self.v.recover_button.click()
        self.assertIsNone(self.w._worker)
        self.assertFalse(list(self.root.iterdir()))
        r, _ = self.outcome("Extracted")
        self.assertEqual((r["entry"]["index"], r["entry"]["range"][0]), (4, ROOT+128))
        self.assertEqual(r["first_cluster"], 5)
        self.v.table.selectRow(0)
        self.assertNotIn("Files extracted", self.v.details.toPlainText())
        self.v.table.selectRow(2)
        self.assertIn("Files extracted", self.v.details.toPlainText())

    def test_r06_stale_partition_discards_pending_candidate(self):
        sample(self.path, multiple=True)
        with patch("src.main.QFileDialog.getOpenFileName", return_value=(str(self.path), "")):
            self.w.open_button.click()
        self.finish("Baseline recorded")
        self.w.verify_button.click()
        self.finish()
        self.w.partition_view.table.selectRow(0)
        self.v.read_button.click()
        self.finish()
        job = self.start()
        self.assertTrue(job.wait(15000))
        self.w.partition_view.table.selectRow(1)
        self.finish("Not verified")
        self.assertIsNone(self.v.result)
        self.assertFalse(self.v.recover_button.isEnabled())
        self.assertEqual(job.report["output_count"], 0)
        self.assertEqual(job.report["status"], "Cancelled")

    def test_r08_changed_image_removes_stale_directory(self):
        sample(self.path)
        self.prepare()
        with self.path.open("r+b") as f:
            f.seek(ROOT + 512)
            f.write(b"!")
        r, _ = self.outcome("Failed", "Mismatch")
        self.assertEqual(r["image"]["verification"], "Mismatch")
        self.assertIsNone(self.v.result)
        self.assertFalse(self.v.recover_button.isEnabled())
        self.assertTrue(self.w.verify_button.isEnabled())
        self.assertFalse(self.w._boot_sectors)

    def test_r09_queued_cancel_retains_match_and_allows_retry(self):
        sample(self.path)
        self.prepare()
        job = self.start()
        self.assertTrue(job.wait(15000))
        self.assertTrue(job.ready)
        self.w.cancel_button.click()
        self.finish()
        self.assertEqual(self.v.status.text(), "Cancelled")
        self.assertFalse(self.v.recovery["outputs"])
        self.assertFalse(list(self.root.rglob("*.bin")))
        self.outcome("Extracted")

    def test_r09_close_in_flight_and_release(self):
        sample(self.path)
        self.prepare()
        job = self.start()
        self.w.close()
        wait_until(lambda: self.w._worker is None and not self.w.isVisible())
        self.assertEqual(job.report["status"], "Cancelled")
        self.assertFalse(list(self.root.rglob("*.bin")))
        self.path.rename(self.path.with_suffix(".closed"))

    def test_r10_picker_and_independent_runs(self):
        sample(self.path)
        self.prepare()
        before = self.v.details.toPlainText()
        self.assertIsNone(self.start(""))
        self.assertEqual(self.v.details.toPlainText(), before)
        self.start(self.path.parent)
        self.finish()
        self.assertEqual(self.v.status.text(), "Failed")
        self.assertIn("outside", self.v.details.toPlainText())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        a, x = self.outcome("Extracted")
        b, y = self.outcome("Extracted")
        self.assertNotEqual(x, y)
        self.assertEqual(a["outputs"], b["outputs"])
        self.assertTrue((x/"run.json").exists())
        self.w.verify_button.click()
        self.finish()
        self.assertIsNone(self.v.recovery)
        self.assertFalse(self.v.recover_button.isEnabled())
