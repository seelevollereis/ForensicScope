"""Root directory workflow with real Qt signals and disposable image copies."""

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

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.directory import parse_root_directory
from src.main import MainWindow

if __package__:
    from .test_directory import EOC, page, slot
    from .test_fat32 import boot
else:
    from test_directory import EOC, page, slot
    from test_fat32 import boot


COURSE = Path(__file__).resolve().parents[2].parent
ARCHIVE = COURSE / "assignment1" / "Assignment1_VHD_Experiment_Evidence.zip"
ROOT = 2097152
SIZE = 67108864


def sample(path, *, words=None, mirror=None, flags=0, multiple=False, pages=None):
    """Sparse synthetic volumes. Expected offsets are independent of the real parser."""
    mbr = bytearray(512)
    mbr[510:] = b"\x55\xaa"
    struct.pack_into("<B3xII", mbr, 450, 0x0C, 2048, 129024)
    if multiple:
        struct.pack_into("<B3xII", mbr, 498, 0x0B, 131072, 129024)
    if words is None:
        words = {2: EOC}
    if mirror is None:
        mirror = words

    with path.open("wb") as out:
        def put(offset, data):
            out.seek(offset)
            out.write(data)

        put(0, mbr)
        put(1048576, boot(flags=flags))
        for start, values in ((1064960, words), (1581056, mirror)):
            for c, value in values.items():
                put(start + c*4, struct.pack("<I", value))
        for offset, data in (pages or {ROOT: page(slot())}).items():
            put(offset, data)
        if multiple:
            put(SIZE, boot(root=5, hidden=131072))
            for start in (SIZE+16384, SIZE+532480):
                put(start + 20, b"\xff\xff\xff\x0f")
            put(SIZE+1048576+1536, page(slot(b"LIVE    BIN")))
        put(SIZE-1 + (66060288 if multiple else 0), b"\0")


class DirectoryWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "测试 root.img"
        self.w = MainWindow()
        self.v = self.w.directory_view
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def until(self, check):
        if check():
            return
        loop = QEventLoop()
        tick, timeout = QTimer(loop), QTimer(loop)
        tick.timeout.connect(lambda: loop.quit() if check() else None)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        tick.start(5)
        timeout.start(15000)
        try:
            loop.exec()
        finally:
            tick.stop()
            timeout.stop()
            tick.timeout.disconnect()
            loop.deleteLater()
        self.assertTrue(check(), "Timed out waiting for the window")

    def close_window(self):
        self.w.close()
        self.until(lambda: self.w._worker is None and not self.w.isVisible())
        self.w.deleteLater()

    def empty(self):
        self.assertIsNone(self.v.result)
        self.assertEqual(self.v.model.rowCount(), 0)
        self.assertFalse(self.v.table.selectionModel().selectedRows())

    def finish(self, status):
        self.until(lambda: self.w._worker is None)
        self.assertEqual(self.w.status_label.text(), status, self.w.detail_label.text())

    def choose(self, path):
        with patch("src.main.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.w.open_button.click()

    def verify(self):
        self.w.verify_button.click()
        self.empty()
        self.assertFalse(self.v.read_button.isEnabled())
        self.finish("Match")

    def prepare(self):
        self.choose(self.path)
        self.empty()
        self.finish("Baseline recorded")
        self.assertFalse(self.v.read_button.isEnabled())
        self.w.tabs.setCurrentWidget(self.v)
        self.verify()
        self.empty()

    def start(self):
        self.assertTrue(self.v.read_button.isEnabled())
        self.v.read_button.click()
        self.empty()
        self.assertEqual(self.w.status_label.text(), "Verifying")
        self.assertEqual(self.v.status.text(), "Reading root directory")
        self.assertFalse(self.w.open_button.isEnabled() or self.w.verify_button.isEnabled())
        self.assertFalse(self.w.partition_view.table.isEnabled() or self.v.read_button.isEnabled())
        self.assertTrue(self.w.cancel_button.isEnabled())

    def read(self, directory="Directory read", integrity="Match"):
        self.start()
        self.finish(integrity)
        self.assertEqual(self.v.status.text(), directory, self.v.details.toPlainText())
        self.assertEqual(self.v.read_button.isEnabled(), integrity == "Match")
        self.assertTrue(self.w.open_button.isEnabled() and self.w.verify_button.isEnabled())
        if integrity != "Match":
            self.empty()
            self.assertIsNone(self.w.volume_view.current_layout)
            self.assertIsNone(self.w.partition_view.verified_partition)
            self.assertFalse(self.w._boot_sectors)
        return self.v.result

    @unittest.skipUnless(ARCHIVE.is_file(), "Assignment 1 archive is absent")
    def test_d01_real_image_and_read_only_details(self):
        with zipfile.ZipFile(ARCHIVE) as z:
            with z.open("02_working_image.dd") as src, self.path.open("xb") as out:
                shutil.copyfileobj(src, out)
        self.assertEqual(self.w.tabs.currentIndex(), 0)
        self.assertEqual(self.w.tabs.tabText(3), "Root Directory")
        self.prepare()
        result = self.read()
        self.assertEqual(result.source, self.w.partition_view.verified_partition)
        self.assertEqual(result.chain.numbers, (2,))
        self.assertEqual((len(result.records), result.candidate_count, result.end_offset), (2, 1, 2097216))
        label, entry = result.records
        self.assertEqual((label.name, label.kind), ("DFIR LAB", "Volume label"))
        self.assertEqual(entry.byte_range, (2097184, 2097216))
        self.assertEqual((entry.name, entry.first_cluster, entry.size), ("?SB_TEST.PDF", 3, 49696))
        self.assertEqual(entry.first_range, (2097664, 2098176))
        self.assertTrue(entry.first_byte_unknown and entry.candidate)
        self.assertEqual(entry.created, "2026-12-05 15:53:36")
        self.assertEqual(entry.modified, entry.created)
        self.assertEqual(entry.accessed, "2026-12-05")
        with zipfile.ZipFile(ARCHIVE) as z:
            control = json.loads(z.read("measurements.json"))
        self.assertEqual(entry.raw, bytes.fromhex(control["entry_after_hex"]))
        self.assertEqual(self.w.current_field.text(), control["working_image_sha256"].lower())
        with self.path.open("rb") as f:
            self.assertEqual(hashlib.file_digest(f, "sha256").hexdigest(), result.source.sha256)
        self.v.table.selectRow(0)
        self.assertIn("[2097152, 2097184)", self.v.details.toPlainText())
        self.v.table.selectRow(1)
        self.assertIn(entry.raw.hex(" ").upper(), self.v.details.toPlainText())
        self.assertTrue(self.v.details.isReadOnly())
        self.assertFalse(self.v.model.flags(self.v.model.index(1, 0)) & Qt.ItemFlag.ItemIsEditable)
        with patch("src.directory_view.QApplication.clipboard") as clipboard:
            try:
                QTest.keyClick(self.v.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
                self.assertIn("?SB_TEST.PDF", clipboard.return_value.setText.call_args.args[0])
            finally:
                # The offscreen backend can retain Ctrl across otherwise unrelated windows.
                QTest.keyRelease(self.v.table, Qt.Key.Key_Control)
        self.w.resize(self.w.minimumSizeHint())
        self.app.processEvents()
        self.assertGreaterEqual(self.v.table.viewport().height(), self.v.table.rowHeight(1))
        self.assertTrue(self.v.table.viewport().rect().intersects(
            self.v.table.visualRect(self.v.model.index(1, 0))))

    def test_d02_scattered_pages_appear_in_chain_order(self):
        named = [slot(f"ITEM{i:04}TXT".encode(), first=20+i) for i in range(32)]
        sample(self.path, words={2: 9, 9: 5, 5: EOC}, pages={
            ROOT: page(*named[:16]), 2100736: page(*named[16:]),
            2098688: page(slot()), 2097664: page(slot(b"DECOY"))})
        self.prepare()
        result = self.read()
        self.assertEqual(self.v.model.rowCount(), 33)
        self.assertEqual(result.chain.numbers, (2, 9, 5))
        self.assertEqual(result.records[16].offset, 2100736)
        self.assertEqual(result.records[32].offset, 2098688)
        self.assertEqual(self.v.table.currentIndex().row(), 32)
        self.assertEqual(self.v.model.index(32, 4).data(), "?BC.TXT")

    def test_d03_empty_and_terminated_directory(self):
        sample(self.path, pages={ROOT: page(bytes(32), slot())})
        self.prepare()
        result = self.read("Empty directory")
        self.assertEqual(result.end_offset, ROOT)
        self.assertEqual(result.candidate_count, 0)
        self.assertEqual(self.v.model.rowCount(), 0)

    def test_d06_directory_cycle_preserves_hash_and_layout(self):
        sample(self.path, words={2: 9, 9: 2})
        self.prepare()
        self.read("Invalid directory chain")
        self.empty()
        self.assertIn("Cycle", self.v.details.toPlainText())
        self.assertIsNotNone(self.w.volume_view.current_layout)

    def test_d07_conflict_and_active_table(self):
        sample(self.path, mirror={2: 9})
        self.prepare()
        self.read("FAT conflict")
        self.empty()
        for expected in ("1064968", "1581064", "0x0FFFFFFF", "0x00000009"):
            self.assertIn(expected, self.v.details.toPlainText())
        self.assertEqual(self.w.current_field.text(), self.w.baseline_field.text())
        self.assertTrue(self.w.partition_view.verified)
        self.assertIsNotNone(self.w.volume_view.current_layout)
        sample(self.path, flags=0x81, words={2: 0}, mirror={2: 9, 9: EOC})
        self.prepare()
        plan = self.read().chain
        self.assertEqual(plan.numbers, (2, 9))
        self.assertEqual([e.table for e in plan.entries], [1, 1])

    def test_d08_one_handle_one_pass_short_reads_and_no_extra_io(self):
        sample(self.path)
        self.prepare()
        handles, reads = [], []
        cuts = (1064969, 1581067, 2097165, 2097197, 2097663)

        def observed(path, mode):
            stream = open(path, mode)
            handles.append(stream)
            read = stream.read
            def short(n):
                pos = stream.tell()
                for cut in cuts:
                    if pos < cut < pos+n:
                        n = cut-pos
                        break
                data = read(n)
                reads.append((pos, len(data)))
                return data
            stream.read = short
            return stream

        with patch("src.evidence.open", observed, create=True):
            result = self.read()
            self.assertEqual(result.records[0].name, "?BC.TXT")
            self.v.table.selectRow(0)
            for i in (1, 2, 0, 3):
                self.w.tabs.setCurrentIndex(i)
                self.app.processEvents()
        self.assertEqual(len(handles), 1)
        self.assertEqual(handles[0].mode, "rb")
        self.assertTrue(handles[0].closed)
        self.assertEqual(reads[:4], [(1064968, 1), (1064969, 3), (1581064, 3), (1581067, 1)])
        expected = 0
        for offset, n in reads[4:]:
            self.assertEqual(offset, expected)
            expected += n
        self.assertEqual(expected, SIZE)
        self.assertTrue(set(cuts).issubset(dict(reads)))

    def test_d08_early_eof_and_io_error(self):
        sample(self.path)
        self.prepare()
        self.read()
        for fault in ("fat", "hash", "error"):
            with self.subTest(fault=fault):
                streams = []
                def broken(path, mode):
                    stream = open(path, mode)
                    streams.append(stream)
                    read = stream.read
                    def stop(n):
                        if fault == "fat" and stream.tell() == 1064968:
                            return read(3)
                        if fault == "fat" and stream.tell() == 1064971:
                            return b""
                        if stream.tell() == ROOT:
                            if fault == "error":
                                raise OSError("test fault")
                            return b""
                        return read(n)
                    stream.read = stop
                    return stream
                with patch("src.evidence.open", broken, create=True):
                    self.read("Not verified", "Not verified")
                self.assertTrue(streams[0].closed)
                self.verify()
                self.read()

    def test_d09_modified_directory_or_tail_is_not_decoded(self):
        sample(self.path)
        self.prepare()
        baseline = self.w.baseline
        self.read()
        for pos in (ROOT+2, SIZE-1):
            with self.subTest(offset=pos):
                with self.path.open("r+b") as f:
                    f.seek(pos)
                    old = f.read(1)
                    f.seek(pos)
                    f.write(bytes([old[0] ^ 1]))
                with patch("src.worker.parse_root_directory") as decode:
                    self.read("Mismatch", "Mismatch")
                    decode.assert_not_called()
                self.assertIs(self.w.baseline, baseline)
                with self.path.open("r+b") as f:
                    f.seek(pos)
                    f.write(old)
                self.verify()
                self.assertEqual(self.read().candidate_count, 1)

    def test_d09_shorter_image_skips_obsolete_addresses(self):
        sample(self.path)
        self.prepare()
        with self.path.open("r+b") as f:
            f.truncate(512)
        with patch("src.worker.plan_root_chain") as plan:
            self.read("Mismatch", "Mismatch")
            plan.assert_not_called()

    def test_d09_raw_fat_word_changes_despite_matching_digest(self):
        sample(self.path)
        self.prepare()
        self.read()
        def changed(path, mode):
            stream = open(path, mode)
            read = stream.read
            def simulate(n):
                if stream.tell() == 1064968 and n == 4:
                    return read(3) + b"\xff"
                return read(n)
            stream.read = simulate
            return stream
        with (patch("src.evidence.open", changed, create=True),
              patch("src.worker.parse_root_directory") as decode):
            self.read("Not verified", "Not verified")
            decode.assert_not_called()
        self.assertIn("FAT entry changed at byte 1064968", self.v.details.toPlainText())
        self.verify()
        self.assertEqual(self.read().candidate_count, 1)

    def test_d10_partition_switch_and_cancel_picker(self):
        sample(self.path, multiple=True)
        self.prepare()
        self.assertFalse(self.v.read_button.isEnabled())
        table = self.w.partition_view.table
        table.selectRow(0)
        first = self.read()
        self.choose("")
        self.assertIs(self.v.result, first)
        with patch("src.evidence.open", create=True) as op:
            table.selectRow(1)
            self.empty()
            self.assertEqual(self.v.status.text(), "Ready to read")
            op.assert_not_called()
        second = self.read()
        self.assertEqual((first.source.slot, second.source.slot), (1, 4))
        self.assertEqual(second.records[0].name, "LIVE.BIN")
        self.assertNotEqual(first.task_id, second.task_id)
        table.clearSelection()
        self.empty()
        self.assertFalse(self.v.read_button.isEnabled())
        self.choose(self.path)
        self.finish("Baseline recorded")
        self.empty()

    def test_d10_parser_exception_does_not_revoke_integrity(self):
        sample(self.path)
        self.prepare()
        self.read()
        layout = self.w.volume_view.current_layout
        for target in ("plan_root_chain", "parse_root_directory"):
            with self.subTest(target=target), patch("src.worker."+target, side_effect=ValueError("injected")):
                self.read("Analysis error")
                self.empty()
                self.assertIn("injected", self.v.details.toPlainText())
                self.assertIs(self.w.volume_view.current_layout, layout)
                self.assertEqual(self.w.current_field.text(), self.w.baseline.sha256)
        self.read()

    def test_d10_cancel_during_verification_and_close(self):
        # Windows app-container TEMP can reject even an unopened file rename (error 650).
        # Run this specific check in a disposable directory on the workspace volume.
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent))
        self.path = Path(directory) / "close.img"
        sample(self.path)
        self.prepare()
        self.read()
        for close in (False, True):
            entered, release = threading.Event(), threading.Event()
            handles = []
            def paused(path, mode):
                stream = open(path, mode)
                handles.append(stream)
                read = stream.read
                def blocked(n):
                    if stream.tell() == ROOT:
                        entered.set()
                        if not release.wait(10):
                            raise TimeoutError("Read was not released")
                    return read(n)
                stream.read = blocked
                return stream
            with patch("src.evidence.open", paused, create=True):
                self.start()
                try:
                    self.until(entered.is_set)
                    if close:
                        self.w.close()
                    else:
                        self.w.cancel_button.click()
                finally:
                    release.set()
                self.finish("Cancelled")
            self.empty()
            self.assertIsNone(self.w.volume_view.current_layout)
            self.assertTrue(handles[0].closed)
            alt = self.path.rename(self.path.with_name("moved.dd"))
            alt.rename(self.path)
            if close:
                self.assertFalse(self.w.isVisible())
            else:
                self.verify()
                self.read()
        self.w.show()
        self.prepare()
        self.read()
        self.assertTrue(self.w.isVisible())

    def test_d10_cancel_decoding_and_late_completion(self):
        sample(self.path)
        self.prepare()
        entered, release = threading.Event(), threading.Event()
        def paused(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Parser was not released")
            return parse_root_directory(*args, **kwargs)
        with patch("src.worker.parse_root_directory", side_effect=paused):
            self.start()
            try:
                self.until(entered.is_set)
                self.w.cancel_button.click()
            finally:
                release.set()
            self.finish("Match")
        self.assertEqual(self.v.status.text(), "Cancelled")
        self.empty()
        self.start()
        self.assertTrue(self.w._worker.wait(10000))
        self.w.cancel_button.click()
        self.finish("Match")
        self.assertEqual(self.v.status.text(), "Cancelled")
        self.empty()
        self.assertEqual(self.read().candidate_count, 1)
