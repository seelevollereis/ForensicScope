import unittest

from src.carving_checks import Limits, validate
from tests.carving_samples import pdf, original


class PDFTests(unittest.TestCase):
    def test_c03_classic(self):
        x = original("PDF")
        r = validate("PDF", x+bytes(16), start=2097664)
        self.assertEqual((r["status"], r["end"]), ("Parsed", 2147360))
        detail = r["details"]
        self.assertEqual((detail["xref_offset"], detail["pages"], detail["live_entries"]), (2146824, 1, 15))
        self.assertEqual(validate("PDF", x[:-6])["status"], "Truncated")
        self.assertEqual(validate("PDF", x[:-1])["length"], 49695)

    def test_c06_embedded_and_line_endings(self):
        for eol in (b"\r", b"\n", b"\r\n", b""):
            x = pdf(payload=b"endstream\nstartxref\n0\n%%EOF\n", eol=eol,
                    extra=rb"/S (abc\(\) (%%EOF)) /A <2525454f46> % %%EOF"+b"\n")
            self.assertEqual(validate("PDF", x+bytes(8))["length"], len(x))
            self.assertEqual(validate("PDF", x+pdf())["length"], len(x))

    def test_c06_bad_tree_or_offsets(self):
        x = pdf()
        for bad in (pdf(kids=b"2 0 R"), pdf(count=2), pdf(root=b"3 0 R"), pdf(length=b"1"),
                    pdf(page=b"/Wrong"), pdf(kids=b"8 0 R"), x.replace(b"0000000009", b"0000000010"),
                    x.split(b"startxref")[0]+b"startxref\n2\n%%EOF\n"):
            self.assertEqual(validate("PDF", bad)["status"], "Invalid")

    def test_c06_unsupported_and_uncertain(self):
        for bad in (pdf(length=b"3 0 R"), pdf(incremental=True), pdf(trailer=b"/Encrypt 1 0 R"),
                    pdf(extra=b"/Linearized 1"), pdf(trailer=b"/XRefStm 9")):
            self.assertEqual(validate("PDF", bad)["status"], "Unsupported")
        self.assertEqual(validate("PDF", pdf()+b"6 0 obj")["status"], "Ambiguous")

    def test_c08_limits(self):
        x = pdf(eol=b"\r\n")
        self.assertEqual(validate("PDF", x, limits=Limits(length=len(x)))["length"], len(x))
        for limit in (Limits(length=len(x)-1), Limits(length=len(x)-2), Limits(objects=3), Limits(depth=1)):
            self.assertEqual(validate("PDF", x, limits=limit)["status"], "Limit reached")
        self.assertEqual(validate("PDF", pdf(incremental=True), limits=Limits(tails=1))["status"], "Limit reached")
