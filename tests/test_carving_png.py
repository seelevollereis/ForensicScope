import unittest
import zlib

from src.carving_checks import Limits, validate
from tests.carving_samples import png, chunk, original


class PNGTests(unittest.TestCase):
    def test_c01_original(self):
        ref = original("PNG")
        r = validate("PNG", ref + b"xxxx", start=2048)
        self.assertEqual((r["status"], r["end"]), ("Structure checked", 4096))
        self.assertEqual(r["details"]["first_idat_crc"], "3BDD3AE2")
        self.assertEqual(r["details"]["decoded_bytes"], 1911)

    def test_c05_chunks(self):
        x = png(split=True, extra=chunk(b"tEXt", b"Name\0"+chunk(b"IEND")))
        r = validate("PNG", x)
        self.assertEqual(r["length"], len(x))
        self.assertEqual(r["details"]["idat_count"], 2)
        self.assertEqual(validate("PNG", x[:-12])["status"], "Truncated")

    def test_c05_crc_deflate_filter(self):
        broken = bytearray(png())
        broken[42] ^= 1
        r = validate("PNG", broken, start=25)
        self.assertEqual((r["stage"], r["details"]["chunk_offset"]), ("CRC", 58))
        self.assertNotEqual(r["details"]["stored_crc"], r["details"]["computed_crc"])
        for bad in [png(payload=b"bad stream"), png(rows=b"\0abcd"), png(rows=b"\0abcdefg"),
                    png(payload=zlib.compress(b"\0abcdef")+b"more")]:
            self.assertEqual(validate("PNG", bad)["stage"], "IDAT decompression")
        self.assertEqual(validate("PNG", png(rows=b"\5abcdef"))["stage"], "Row filter")

    def test_c05_palette(self):
        args = dict(depth=1, mode=3, rows=b"\0\0")
        ok = png(**args, extra=chunk(b"PLTE", bytes(6)))
        self.assertEqual(validate("PNG", ok)["length"], len(ok))
        for bad in [png(**args), png(**args, extra=chunk(b"PLTE", bytes(9))),
                    png(depth=4), png(extra=chunk(b"IHDR", bytes(13)))]:
            self.assertEqual(validate("PNG", bad)["status"], "Invalid")
        for x in (png(interlace=1), png(extra=chunk(b"acTL")), png(extra=chunk(b"ABCD"))):
            self.assertEqual(validate("PNG", x)["status"], "Unsupported")

    def test_c08_limits(self):
        for kwargs in ({"pixels": 1}, {"decoded": 6}):
            self.assertEqual(validate("PNG", png(), limits=Limits(**kwargs))["status"], "Limit reached")
        self.assertEqual(validate("PNG", png(w=100000000))["status"], "Limit reached")
        self.assertEqual(validate("PNG", png(payload=zlib.compress(bytes(100000))))["status"], "Invalid")
