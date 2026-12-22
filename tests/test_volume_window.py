"""End-to-end tests of verification, bounded capture and FAT32 selection."""

import hashlib
import json
import shutil
import struct
import tempfile
import threading
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from src.evidence import hash_image
from src.fat32 import parse_fat32_bpb
from src.main import MainWindow

if __package__:
    from .test_fat32 import boot
else:
    from test_fat32 import boot


COURSE = Path(__file__).resolve().parents[1].parent.parent
ARCHIVE = COURSE / "assignment1" / "Assignment1_VHD_Experiment_Evidence.zip"


def write_image(path, *, multiple=False, overrun=False):
    # The first VBR starts exactly on a 1 MiB boundary. The other is inside a block.
    records = [(1, 2048, 2)]
    if multiple:
        records.append((4, 69000, 5))
    mbr = bytearray(512)
    mbr[510:] = b"\x55\xaa"
    for slot, start, _ in records:
        struct.pack_into("<B3xII", mbr, 450 + 16 * (slot - 1), 0x0C, start, 66581)
    with path.open("wb") as out:
        out.write(mbr)
        for slot, start, root in records:
            out.seek(start * 512)
            out.write(boot(hidden=start, fat=512, total=66582 if overrun else 66581, root=root))
        # Leave one sector outside the partition for B05 and B10.
        out.seek((records[-1][1] + 66582) * 512 - 1)
        out.write(b"\0")


class VolumeWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "卷 1.dd"
        self.w = MainWindow()
        self.volume = self.w.volume_view
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.close_window)

    def wait_until(self, check):
        if check():
            return
        loop = QEventLoop()
        timer, timeout = QTimer(loop), QTimer(loop)
        timer.timeout.connect(lambda: loop.quit() if check() else None)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timer.start(5)
        timeout.start(15000)
        try:
            loop.exec()
        finally:
            timer.stop()
            timeout.stop()
            timer.timeout.disconnect()
            loop.deleteLater()
        self.assertTrue(check(), "Timed out waiting for volume UI")

    def close_window(self):
        self.w.close()
        self.wait_until(lambda: self.w._worker is None and not self.w.isVisible())
        self.w.deleteLater()

    def finish(self, expected):
        self.wait_until(lambda: self.w._worker is None)
        self.assertEqual(self.w.status_label.text(), expected, self.w.detail_label.text())

    def choose(self, path):
        with patch("src.main.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.w.open_button.click()

    def open_sample(self):
        self.choose(self.path)
        self.finish("Baseline recorded")
        self.assertEqual(self.volume.status.text(), "Verification required")
        self.assertFalse(self.w.baseline.captures)
        self.assert_empty()
        self.w.tabs.setCurrentWidget(self.volume)
        self.app.processEvents()

    def verify(self, expected="Match"):
        self.w.verify_button.click()
        self.assertEqual(self.volume.status.text(), "Verifying")
        self.assert_empty()
        self.finish(expected)

    def assert_empty(self):
        self.assertIsNone(self.volume.current_layout)
        self.assertFalse(self.w._boot_sectors)
        self.assertEqual(self.volume.fields.rowCount(), 0)
        self.assertEqual(self.volume.regions.rowCount(), 0)

    @unittest.skipUnless(ARCHIVE.is_file(), "Assignment 1 archive is absent")
    def test_b01_real_dd_automatic_selection_and_all_fields(self):
        with zipfile.ZipFile(ARCHIVE) as z:
            metadata = json.loads(z.read("measurements.json"))
            with z.open("02_working_image.dd") as stream, self.path.open("xb") as copy:
                shutil.copyfileobj(stream, copy)
        self.assertEqual(self.w.tabs.currentIndex(), 0)
        self.assertEqual(self.w.tabs.tabText(2), "Volume Information")
        self.open_sample()
        self.verify()
        self.assertEqual(self.volume.status.text(), "FAT32 layout valid")
        current = self.volume.current_layout
        self.assertEqual(current.source, self.w.partition_view.verified_partition)
        self.assertEqual(current.source.sha256, metadata["working_image_sha256"].lower())
        self.assertEqual(current.fat_ranges, ((1064960, 1581056), (1581056, 2097152)))
        self.assertEqual(current.volume_end, 67108864)
        self.assertEqual(current.cluster_count, 126976)
        self.assertEqual(current.root_range, (2097152, 2097664))
        self.assertEqual(current.cluster_range(3)[0], metadata["data_offset"])
        self.assertEqual(self.volume.regions.rowCount(), 5)
        self.assertEqual(self.volume.fields.rowCount(), 17)
        self.assertEqual(self.volume.regions.item(4, 1).text(), "2,097,152")
        self.assertEqual(self.volume.regions.item(4, 2).text(), "2,097,664")
        with self.path.open("rb") as file:
            file.seek(1048576)
            vbr = file.read(512)
            file.seek(0)
            self.assertEqual(hashlib.file_digest(file, "sha256").hexdigest(), current.source.sha256)
        for field in self.volume.result.fields:
            self.assertEqual(field.raw, vbr[field.offset:field.offset + field.length])
        self.assertEqual([field.value for field in self.volume.result.fields],
                         [512, 1, 32, 2, 0, 0, 0, 2048, 129024, 1008,
                          0, 0, 2, 1, 6, "FAT32", 0xAA55])

    def test_b05_match_does_not_excuse_one_sector_overrun(self):
        write_image(self.path, overrun=True)
        self.open_sample()
        self.w.tabs.setCurrentIndex(0)
        self.verify()
        self.w.tabs.setCurrentWidget(self.volume)
        self.app.processEvents()
        self.assertEqual(self.w.partition_view.status.text(), "Valid MBR")
        self.assertEqual(self.volume.status.text(), "Invalid BPB")
        self.assertIn("exceeds partition end", self.volume.message.toPlainText())
        self.assertIn("by 512 B", self.volume.message.toPlainText())
        self.assertEqual([cell.text() for cell in self.volume.fields.selectedItems()],
                         ["BPB_TotSec32", "32", "16 04 01 00", "66,582"])
        table = self.volume.fields
        self.assertTrue(table.viewport().rect().intersects(table.visualItemRect(table.currentItem())))
        self.assertEqual(self.volume.fields.rowCount(), 17)
        self.assertIsNone(self.volume.current_layout)
        self.assertEqual(self.volume.regions.rowCount(), 0)

    def test_b09_two_partitions_across_short_reads_and_no_reopen(self):
        write_image(self.path, multiple=True)
        handles, offsets = [], []
        # Deliberately split a VBR after byte 17 and another after byte 305.
        cuts = [1048576 + 17, 69000 * 512 + 305]
        def observed(path, mode):
            stream = open(path, mode)
            handles.append(stream)
            reads = []
            offsets.append(reads)
            original = stream.read
            def read(n):
                pos = stream.tell()
                for cut in cuts:
                    if pos < cut < pos + n:
                        n = cut - pos
                        break
                piece = original(n)
                reads.append((pos, len(piece)))
                return piece
            stream.read = read
            return stream

        with (patch("src.evidence.open", observed, create=True),
              patch("src.main.parse_fat32_bpb", wraps=parse_fat32_bpb) as parser):
            self.open_sample()
            self.w.partition_view.table.selectRow(1)
            self.assertEqual(self.volume.status.text(), "Verification required")
            self.verify()
            parser.assert_not_called()
            self.assertEqual(self.volume.status.text(), "Select a FAT32 candidate")
            self.assertIsNone(self.volume.current_layout)
            self.assertEqual(len(self.w._boot_sectors), 2)
            for row, slot, cluster in [(0, 1, 2), (1, 4, 5), (0, 1, 2)]:
                self.w.tabs.setCurrentIndex(1)
                self.w.partition_view.table.selectRow(row)
                self.w.tabs.setCurrentIndex(2)
                info = self.volume.current_layout
                self.assertEqual((info.source.slot, info.root_cluster), (slot, cluster))
                self.assertEqual(self.volume.source_label.text().split()[1], str(slot))
            self.assertEqual(len(handles), 2)
            self.assertTrue(all(f.closed for f in handles))
            for reads in offsets:
                pos = 0
                for offset, n in reads:
                    self.assertEqual(offset, pos)
                    pos += n
                self.assertEqual(pos, self.path.stat().st_size)
                self.assertTrue(set(cuts).issubset(dict(reads)))

    def test_b09_missing_snapshot_needs_another_verification(self):
        write_image(self.path)
        with patch("src.worker.parse_mbr", side_effect=RuntimeError("MBR fault")):
            self.open_sample()
        self.verify()
        self.assertEqual(self.volume.status.text(), "Verify again to capture this volume")
        self.assert_empty()
        self.verify()
        self.assertEqual(self.volume.current_layout.source.slot, 1)

    def test_b09_truncated_capture_never_reuses_a_valid_layout(self):
        write_image(self.path)
        self.open_sample()
        self.verify()
        self.assertIsNotNone(self.volume.current_layout)

        def truncate(*args, **kwargs):
            digest = hash_image(*args, **kwargs)
            (start, sector), = digest.captures
            return replace(digest, captures=((start, sector[:-1]),))

        with patch("src.worker.hash_image", side_effect=truncate):
            self.verify()
        self.assertEqual(self.volume.status.text(), "Invalid BPB")
        self.assertIn("received 511", self.volume.message.toPlainText())
        self.assertIsNone(self.volume.current_layout)
        self.assertEqual(self.volume.fields.rowCount(), 0)
        self.verify()
        self.assertIsNotNone(self.volume.current_layout)

    def test_b10_bpb_and_outside_changes_are_rejected_before_parsing(self):
        write_image(self.path)
        self.open_sample()
        self.verify()
        previous = self.volume.current_layout
        self.assertIsNotNone(previous)
        for pos in (1048576 + 44, self.path.stat().st_size - 1):
            with self.subTest(offset=pos):
                with self.path.open("r+b") as f:
                    f.seek(pos)
                    old = f.read(1)
                    f.seek(pos)
                    f.write(bytes([old[0] ^ 1]))
                with patch("src.main.parse_fat32_bpb") as parser:
                    self.verify("Mismatch")
                    self.assert_empty()
                    parser.assert_not_called()
                with self.path.open("r+b") as f:
                    f.seek(pos)
                    f.write(old)
                self.verify()
                self.assertEqual(self.volume.current_layout, previous)

    def test_b10_cancel_picker_switch_and_parser_failure(self):
        write_image(self.path)
        self.open_sample()
        self.verify()
        original = self.volume.current_layout
        self.choose("")
        self.assertIs(self.volume.current_layout, original)
        with patch("src.main.parse_fat32_bpb", side_effect=RuntimeError("test fault")):
            self.verify()
            self.assertEqual(self.volume.status.text(), "Analysis error")
            self.assertIn("test fault", self.volume.message.toPlainText())
            self.assertIsNone(self.volume.current_layout)
            self.assertEqual(self.w.partition_view.verified_partition, original.source)
            self.assertEqual(self.w.current_field.text(), original.source.sha256)
        self.verify()
        self.assertEqual(self.volume.current_layout, original)
        self.path = self.folder / "other.img"
        self.path.write_bytes(bytes(512))
        self.choose(self.path)
        self.assert_empty()
        self.finish("Baseline recorded")
        self.verify()
        self.assertEqual(self.volume.status.text(), "No eligible partition")
        self.assert_empty()

    def test_b10_cancel_read_and_error_do_not_commit_snapshots(self):
        write_image(self.path)
        self.open_sample()
        self.verify()
        self.assertIsNotNone(self.volume.current_layout)
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                release, entered = threading.Event(), threading.Event()
                streams = []

                def observed(path, mode):
                    stream = open(path, mode)
                    streams.append(stream)
                    read = stream.read
                    def pause(size):
                        if stream.tell() > 1048576:
                            entered.set()
                            if not release.wait(8):
                                raise TimeoutError("Test did not release the read")
                            if not cancel:
                                raise OSError("simulated read error")
                        return read(size)
                    stream.read = pause
                    return stream

                with patch("src.evidence.open", observed, create=True):
                    self.w.verify_button.click()
                    try:
                        self.wait_until(entered.is_set)
                        self.assert_empty()
                        if cancel:
                            self.w.cancel_button.click()
                    finally:
                        release.set()
                    self.finish("Cancelled" if cancel else "Not verified")
                self.assertTrue(streams[0].closed)
                self.assert_empty()
                self.verify()
                self.assertIsNotNone(self.volume.current_layout)
        self.w.verify_button.click()
        self.assertTrue(self.w._worker.wait(8000))
        self.w.cancel_button.click()
        self.finish("Cancelled")
        self.assert_empty()
