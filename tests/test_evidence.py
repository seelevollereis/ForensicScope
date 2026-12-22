import hashlib
import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, call, patch

from src.evidence import EvidenceError, ReadCancelled, hash_image


MIB = 1024 * 1024


class HashImageTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.image = self.folder / "取证 样本.DD"
        self.cancel = Event()
        self.opened = Mock()
        self.progress = Mock()

    def read(self, path):
        return hash_image(
            path,
            cancelled=self.cancel.is_set,
            on_open=self.opened,
            on_progress=self.progress,
        )

    def test_read_only_digest_and_partial_last_block(self):
        data = bytes(range(256)) * 4096 + b"last block"
        self.image.write_bytes(data)
        with patch("src.evidence.open", wraps=open) as opener:
            result = self.read(str(self.image))

        opener.assert_called_once_with(self.image, "rb")
        self.opened.assert_called_once_with(len(data))
        self.assertEqual(
            self.progress.call_args_list,
            [call(MIB, len(data)), call(len(data), len(data))],
        )
        self.assertEqual(result.path, self.image)
        self.assertEqual(result.size, len(data))
        self.assertEqual(result.sha256, hashlib.sha256(data).hexdigest())
        timestamp = datetime.fromisoformat(result.timestamp)
        self.assertEqual(timestamp.utcoffset(), timedelta(0))
        self.assertEqual(self.image.read_bytes(), data)
        self.assertEqual(list(self.folder.iterdir()), [self.image])

    def test_rereads_same_size_img_even_at_same_mtime(self):
        image = self.folder / "第二 份.img"
        image.write_bytes(b"abc")
        original = image.stat()
        baseline = self.read(image)
        for data in (b"abX", b"abc"):
            image.write_bytes(data)
            os.utime(image, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.assertEqual(self.read(image).sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(baseline.sha256, hashlib.sha256(b"abc").hexdigest())

    def test_rejects_invalid_images_before_reporting_open(self):
        self.image.touch()
        invalid = self.folder / "file.zip"
        invalid.write_bytes(b"x")
        directory = self.folder / "folder.img"
        directory.mkdir()
        for path, reason in (
            (self.image, "empty"),
            (invalid, r"\.dd or \.img"),
            (directory, "regular"),
            (self.folder / "missing.dd", "not found"),
            ("https://example.invalid/image.img", "local"),
            (r"\\server\share\disk.dd", "local"),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(EvidenceError, reason):
                self.read(path)
        self.opened.assert_not_called()
        self.progress.assert_not_called()

    def test_permission_denied(self):
        self.image.write_bytes(b"x")
        with patch("src.evidence.open", side_effect=PermissionError):
            with self.assertRaisesRegex(EvidenceError, "Permission denied"):
                self.read(self.image)
        self.opened.assert_not_called()

    def test_read_error_and_early_eof_discard_partial_data_and_close(self):
        self.image.write_bytes(b"abc")
        for outcome in (OSError("read failure"), b""):
            with self.subTest(outcome=outcome), open(self.image, "rb") as stream:
                with (
                    patch("src.evidence.open", return_value=stream),
                    patch.object(stream, "read", side_effect=[b"a", outcome]),
                    self.assertRaises(EvidenceError),
                ):
                    self.read(self.image)
                self.assertTrue(stream.closed)

    def test_detects_modified_time_during_read(self):
        self.image.write_bytes(b"x" * (MIB + 1))
        initial = self.image.stat()

        def touch_image(done, total):
            times = (initial.st_atime_ns, initial.st_mtime_ns + 100_000_000)
            os.utime(self.image, ns=times)

        self.progress.side_effect = touch_image
        with self.assertRaisesRegex(EvidenceError, "changed"):
            self.read(self.image)
        self.image.unlink()

    def test_detects_growth_during_read(self):
        self.image.write_bytes(b"abc")

        def append_byte(done, total):
            if done == total:
                with open(self.image, "ab") as writer:
                    writer.write(b"x")

        self.progress.side_effect = append_byte
        with self.assertRaisesRegex(EvidenceError, "changed"):
            self.read(self.image)

    def test_detects_replacement_even_with_identical_size_and_mtime(self):
        self.image.write_bytes(b"abc")
        original = self.image.stat()
        replacement = self.folder / "replacement.dd"
        replacement.write_bytes(b"xyz")
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))

        # Simulate a path swap without relying on Windows sharing permissions.
        other = replacement.stat()
        self.assertEqual(other.st_size, original.st_size)
        self.assertEqual(other.st_mtime_ns, original.st_mtime_ns)
        self.assertFalse(os.path.samestat(original, other))

        def swap_path(done, total):
            path_stat.return_value = other

        with patch.object(Path, "stat", return_value=original) as path_stat:
            self.progress.side_effect = swap_path
            with self.assertRaisesRegex(EvidenceError, "replaced"):
                self.read(self.image)

    def test_cancel_before_open(self):
        self.cancel.set()
        with self.assertRaises(ReadCancelled):
            self.read(self.image)
        self.opened.assert_not_called()

    def test_cancel_after_first_or_last_block_releases_handle(self):
        self.progress.side_effect = lambda *_: self.cancel.set()
        for size in (MIB + 1, MIB):
            with self.subTest(size=size):
                self.cancel.clear()
                self.progress.reset_mock()
                self.image.write_bytes(b"x" * size)
                with self.assertRaises(ReadCancelled):
                    self.read(self.image)
                self.progress.assert_called_once_with(MIB, size)
                self.image.unlink()
