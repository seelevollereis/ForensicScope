import unittest
from unittest.mock import patch

from src.carving_checks import Check, Limits, validate
from src.jpeg_validator import _segments
from tests.carving_samples import jpeg, original


class JPEGTests(unittest.TestCase):
    def test_c02_com(self):
        j = original("JPEG")
        x = j[:20]+bytes.fromhex("FF FE 00 06 41 FF D9 42")+j[20:]
        for data in (j, x):
            r = validate("JPEG", data+b"X", start=11)
            self.assertEqual((r["status"], r["length"]), ("Decoded", len(data)))
            self.assertEqual(r["details"]["marker_offset"], 11+len(data)-2)
            self.assertEqual((r["details"]["decoded_width"], r["details"]["decoded_height"]), (256, 144))
        self.assertEqual(len(x), 8620)
        self.assertEqual(validate("JPEG", j[:-2])["status"], "Truncated")

    def test_c02_progressive(self):
        j = jpeg(True)
        r = validate("JPEG", j)
        self.assertEqual(r["status"], "Decoded")
        self.assertGreater(r["details"]["scans"], 1)

    def test_c06_entropy_markers(self):
        j = jpeg()[:-2] + bytes.fromhex("FF 00 FF D0 45 FF FF D9")
        self.assertEqual(_segments(Check(j, 0, True, Limits(), lambda: None)), len(j))

    def test_c06_broken(self):
        j = jpeg()
        for bad in (j[:24], j[:-2], j[:4]+b"\xff\xff"+j[6:], j[:4]+b"\0\1"+j[6:],
                    j[:2]+b"\xff\xd9", j[:2]+b"\xff\xd8"+j[2:]):
            self.assertIsNone(validate("JPEG", bad)["end"])
        # Remove the quantization tables without changing marker alignment.
        while b"\xff\xdb" in j:
            i = j.index(b"\xff\xdb")
            j = j[:i]+j[i+2+int.from_bytes(j[i+2:i+4], "big"):]
        r = validate("JPEG", j)
        self.assertEqual((r["status"], r["stage"]), ("Invalid", "JPEG decode"))

    def test_c08_predecode_limit_and_plugin(self):
        j = jpeg()
        self.assertEqual(validate("JPEG", j, limits=Limits(pixels=255))["status"], "Limit reached")
        with patch("src.jpeg_validator.jpeg_available", return_value=False):
            self.assertEqual(validate("JPEG", j)["status"], "Unsupported")
