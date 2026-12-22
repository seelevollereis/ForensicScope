"""Exercise the read-only pipeline and both tabs, including failure transitions."""

import hashlib
import json
import shutil
import struct
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QAbstractItemView, QApplication

from src.main import MainWindow
from src.mbr import parse_mbr


COURSE = Path(__file__).resolve().parents[1].parent.parent
ASSIGNMENT_1 = COURSE / "assignment1" / "Assignment1_VHD_Experiment_Evidence.zip"
ASSIGNMENT_3 = COURSE / "assignment3" / "Assignment3_Experiment.zip"


def make_image(*records, size=4096):
    data = bytearray(size)
    data[510:512] = b"\x55\xaa"
    for slot, code, start, length in records:
        struct.pack_into("<B3xII", data, 450 + (slot - 1) * 16, code, start, length)
    return bytes(data)


class PartitionWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "测试 copy.DD"
        self.path.write_bytes(make_image((3, 0x0B, 1, 7)))
        self.w = MainWindow()
        self.view = self.w.partition_view
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def wait_until(self, condition):
        if condition():
            return
        loop = QEventLoop()
        poll, deadline = QTimer(loop), QTimer(loop)
        poll.timeout.connect(lambda: loop.quit() if condition() else None)
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        poll.start(5)
        deadline.start(10000)
        try:
            loop.exec()
        finally:
            poll.stop()
            deadline.stop()
            poll.timeout.disconnect()
            loop.deleteLater()
        self.assertTrue(condition(), "Timed out waiting for the UI")

    def close_window(self):
        self.w.close()
        self.wait_until(lambda: self.w._worker is None and not self.w.isVisible())
        self.w.deleteLater()

    def finish(self, status):
        self.wait_until(lambda: self.w._worker is None)
        self.assertEqual(self.w.status_label.text(), status, self.w.detail_label.text())

    def choose(self, path):
        with patch("src.main.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.w.open_button.click()

    def open_image(self, path):
        self.choose(path)
        self.finish("Baseline recorded")
        self.assertEqual(self.w.current_field.text(), "")
        self.w.tabs.setCurrentWidget(self.view)
        self.app.processEvents()
        self.assertTrue(self.view.isVisible())

    def verify(self, expected="Match"):
        self.w.verify_button.click()
        self.assertEqual(self.w.status_label.text(), "Verifying")
        self.assertIsNone(self.view.verified_partition)
        self.finish(expected)

    def assert_cleared(self):
        self.assertIsNone(self.view.source)
        self.assertIsNone(self.view.report)
        self.assertIsNone(self.view.selected_slot)
        self.assertIsNone(self.view.verified_partition)
        self.assertEqual(self.view.table.rowCount(), 0)
        self.assertEqual(self.view.details.toPlainText(), "")

    def sample(self, archive, name):
        target = self.folder / name
        with archive.open(name) as source, target.open("xb") as out:
            shutil.copyfileobj(source, out)
        return target

    @unittest.skipUnless(ASSIGNMENT_1.is_file(), "Assignment 1 archive is absent")
    def test_p01_course_image_and_selection_binding(self):
        with zipfile.ZipFile(ASSIGNMENT_1) as archive:
            expected = json.loads(archive.read("measurements.json"))["working_image_sha256"].lower()
            sample = self.sample(archive, "02_working_image.dd")
        self.assertEqual(self.w.tabs.tabText(self.w.tabs.currentIndex()), "SHA-256 comparison")
        self.assertEqual(self.w.tabs.tabText(1), "Partition Information")
        self.open_image(sample)
        self.assertEqual(self.view.snapshot.text(), "Baseline snapshot")
        self.assertEqual(self.view.source, (expected, 67108864))
        self.assertEqual(self.view.selected_slot, 1)
        self.assertIsNone(self.view.verified_partition)
        table = self.view.table
        self.assertEqual(table.editTriggers(), QAbstractItemView.EditTrigger.NoEditTriggers)
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual([table.item(0, i).text() for i in range(6)], [
            "1", "0x0C · FAT32 candidate", "2,048", "129,024", "1,048,576", "66,060,288",
        ])
        self.assertIn("[446, 462)", self.view.details.toPlainText())
        self.assertIn("[1048576, 67108864)", self.view.details.toPlainText())
        self.verify()
        self.assertEqual(self.view.verified_partition, (expected, 67108864, 1, 1048576, 67108864))
        self.assertEqual(self.w.current_field.text(), expected)
        with sample.open("rb") as f:
            self.assertEqual(hashlib.file_digest(f, "sha256").hexdigest(), expected)

    def test_p02_one_open_short_first_read_and_no_rewind(self):
        data = self.path.read_bytes()
        opened, offsets = [], []

        def observed_open(path, mode):
            self.assertEqual(mode, "rb")
            stream = open(path, mode)
            opened.append(stream)
            read = stream.read

            def read_chunk(size):
                pos = stream.tell()
                offsets.append(pos)
                return read(11 if pos == 0 else size)
            stream.read = read_chunk
            return stream

        with (patch("src.evidence.open", observed_open, create=True),
              patch("src.worker.parse_mbr", wraps=parse_mbr) as parser):
            self.open_image(self.path)
            self.assertEqual(len(opened), 1)
            self.assertEqual(self.w.baseline.prefix, data[:512])
            self.assertIsInstance(self.w.baseline.prefix, bytes)
            self.verify()
        self.assertEqual(len(opened), 2)
        self.assertTrue(all(f.closed for f in opened))
        self.assertEqual(offsets, [0, 11, len(data)] * 2)
        self.assertEqual(parser.call_count, 2)
        for call in parser.call_args_list:
            self.assertEqual(call.args, (data[:512], len(data)))
        self.assertEqual(self.view.selected_slot, 3)
        self.assertEqual(self.w.current_field.text(), hashlib.sha256(data).hexdigest())

    @unittest.skipUnless(ASSIGNMENT_3.is_file(), "Assignment 3 archive is absent")
    def test_p04_hash_match_without_a_partition_table(self):
        with zipfile.ZipFile(ASSIGNMENT_3) as archive:
            sample = self.sample(archive, "reversed.dd")
        self.open_image(sample)
        self.assertEqual(self.w.baseline.prefix[510:512], b"\x6c\x6d")
        self.verify()
        self.assertEqual(self.view.status.text(), "No MBR signature")
        self.assertIn("6C 6D", self.view.details.toPlainText())
        self.assertIsNone(self.view.verified_partition)
        self.assertEqual(self.view.table.rowCount(), 0)

    def test_p05_overrun_preserves_diagnostic_and_never_selects(self):
        self.path.write_bytes(make_image((1, 0x0C, 1, 8)))
        self.open_image(self.path)
        self.verify()
        self.assertEqual(self.view.status.text(), "Invalid layout")
        self.view.table.selectRow(0)
        self.assertIsNone(self.view.selected_slot)
        self.assertIsNone(self.view.verified_partition)
        for part in ("Slot 1", "[512, 4608)", "4,096 B"):
            self.assertIn(part, self.view.details.toPlainText())

    def test_p06_multiple_candidates_and_inspection_of_other_types(self):
        self.path.write_bytes(make_image((1, 0x0C, 1, 2), (3, 0x0B, 3, 3), (4, 7, 6, 2)))
        self.open_image(self.path)
        self.assertIsNone(self.view.selected_slot)
        self.verify()
        self.assertIsNone(self.view.verified_partition)
        self.view.table.selectRow(1)
        self.assertEqual(self.view.selected_slot, 3)
        self.assertEqual(self.view.verified_partition.start, 1536)
        self.view.table.selectRow(2)
        self.assertIn("Slot 4", self.view.details.toPlainText())
        self.assertIsNone(self.view.verified_partition)

    def test_p08_changed_tail_hides_table_and_restore_recovers(self):
        data = self.path.read_bytes()
        self.open_image(self.path)
        self.verify()
        baseline = self.w.baseline
        expected = self.view.verified_partition
        self.assertIsNotNone(expected)
        changed = data[:-1] + bytes([data[-1] ^ 1])
        self.path.write_bytes(changed)
        self.verify("Mismatch")
        self.assertEqual(self.w.current_field.text(), hashlib.sha256(changed).hexdigest())
        self.assertIs(self.w.baseline, baseline)
        self.assert_cleared()
        self.path.write_bytes(data)
        self.verify()
        self.assertEqual(self.view.verified_partition, expected)

    def test_p09_picker_cancel_and_switch_to_short_file(self):
        self.open_image(self.path)
        self.verify()
        previous = self.view.verified_partition
        self.choose("")
        self.assertEqual(self.view.verified_partition, previous)
        other = self.folder / "small.img"
        other.write_bytes(b"abc")
        self.choose(other)
        self.assert_cleared()
        self.finish("Baseline recorded")
        self.assertEqual(self.view.status.text(), "Image too short")
        self.assertEqual(self.w.baseline.prefix, b"abc")
        self.assertFalse(self.view.report.entries)

    def test_p09_read_fault_and_late_cancellation(self):
        self.open_image(self.path)
        self.verify()
        baseline = self.w.baseline
        with patch("src.evidence.open", side_effect=OSError("test failure"), create=True):
            self.verify("Not verified")
        self.assert_cleared()
        self.verify()
        self.w.verify_button.click()
        self.assertTrue(self.w._worker.wait(5000))
        self.w.cancel_button.click()
        self.finish("Cancelled")
        self.assert_cleared()
        self.assertIs(self.w.baseline, baseline)
        self.assertFalse(self.w.current_field.text())

    def test_p09_interrupted_read_and_close_release_file(self):
        self.open_image(self.path)
        self.verify()
        for close in (False, True):
            with self.subTest(close=close):
                entered, release = threading.Event(), threading.Event()
                handles = []

                def slow_open(path, mode):
                    stream = open(path, mode)
                    handles.append(stream)
                    read = stream.read

                    def controlled_read(size):
                        block = read(size)
                        entered.set()
                        if not release.wait(6):
                            raise TimeoutError("Read was not released")
                        return block
                    stream.read = controlled_read
                    return stream

                with patch("src.evidence.open", slow_open, create=True):
                    self.w.verify_button.click()
                    try:
                        self.wait_until(entered.is_set)
                        self.assert_cleared()
                        if close:
                            self.w.close()
                        else:
                            self.w.cancel_button.click()
                    finally:
                        release.set()
                    self.finish("Cancelled")
                self.assert_cleared()
                self.assertTrue(handles[0].closed)
                self.assertEqual(self.w.isVisible(), not close)
                if not close:
                    self.verify()

    def test_p09_parser_fault_isolated_from_integrity_and_retried(self):
        fault = RuntimeError("synthetic parser fault")
        with patch("src.worker.parse_mbr", side_effect=fault):
            self.open_image(self.path)
            self.assertEqual(self.view.status.text(), "Analysis error")
            self.verify()
            self.assertIn("synthetic parser fault", self.view.details.toPlainText())
            self.assertIsNone(self.view.verified_partition)
            self.assertEqual(self.w.baseline.sha256, self.w.current_field.text())
        self.verify()
        self.assertEqual(self.view.verified_partition.slot, 3)
