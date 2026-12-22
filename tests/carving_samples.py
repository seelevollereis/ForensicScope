"""Synthetic inputs and private course fixtures. Never imported by the application."""

from hashlib import sha256
from pathlib import Path
from struct import pack
from unittest import SkipTest
from zipfile import ZipFile
import zlib

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageWriter


ROOT = Path(__file__).resolve().parents[3]
A3 = ROOT/"assignment3"/"Assignment3_Experiment.zip"
A1 = ROOT/"assignment1"/"Assignment1_VHD_Experiment_Evidence.zip"
PPT = ROOT/"FileCarving.pptx"
REFS = {"PNG": (A3, "original.png"), "JPEG": (PPT, "docProps/thumbnail.jpeg"),
        "PDF": (A1, "original/USB_Test.pdf")}
RANGES = [(1048573, 1050621), (1050638, 1059250), (1059279, 1108975)]
MIX_SHA = "3fd224d75587fc82c23b22cbe4220583fc97a39d68139fdf60bf2cce1b556eae"


def member(path, name):
    if not path.is_file():
        raise SkipTest(f"Missing private course data: {path.name}")
    with ZipFile(path) as z:
        return z.read(name)


def original(fmt):
    return member(*REFS[fmt])


def mixed():
    data = (bytes(1048573) + original("PNG") + b"\xc5"*17 + original("JPEG")
            + b"\xa5"*29 + original("PDF") + bytes(31))
    assert len(data) == 1109006 and sha256(data).hexdigest() == MIX_SHA
    return data


def chunk(key, data=b""):
    return pack(">I", len(data)) + key + data + pack(">I", zlib.crc32(key + data))


def png(*, w=2, h=1, mode=2, depth=8, interlace=0, extra=b"", rows=b"\0abcdef",
        payload=None, split=False):
    ihdr = pack(">IIBBBBB", w, h, depth, mode, 0, 0, interlace)
    encoded = zlib.compress(rows) if payload is None else payload
    parts = [encoded[:3], encoded[3:]] if split else [encoded]
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + extra
            + b"".join(chunk(b"IDAT", p) for p in parts) + chunk(b"IEND"))


def jpeg(progressive=False):
    image = QImage(16, 16, QImage.Format.Format_RGB32)
    image.fill(0xff2e626f)
    b = QBuffer()
    b.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(b, b"jpeg")
    writer.setProgressiveScanWrite(progressive)
    if not writer.write(image):
        raise RuntimeError(writer.errorString())
    return bytes(b.data())


def pdf(*, payload=b"hello", eol=b"\n", kids=b"3 0 R", count=1, trailer=b"",
        length=None, page=b"/Page", extra=b"", root=b"1 0 R", incremental=False):
    n = str(len(payload)).encode() if length is None else length
    items = [b"<< /Type /Catalog /Pages 2 0 R "+extra+b" >>",
             b"<< /Type /Pages /Count %d /Kids ["%count + kids+b"] >>",
             b"<< /Type "+page+b" /Parent 2 0 R /Contents 4 0 R >>",
             b"<< /Length "+n+b" >>\nstream\n"+payload+b"\nendstream"]
    b = bytearray(b"%PDF-1.7\n")
    table = bytearray(b"xref\n0 5\n0000000000 65535 f \n")
    for i, item in enumerate(items, 1):
        table.extend(b"%010d 00000 n \n" % len(b))
        b.extend(b"%d 0 obj\n" % i + item + b"\nendobj\n")
    start = len(b)
    b.extend(table + b"trailer\n<< /Size 5 /Root "+root+b" "+trailer+b" >>\n")
    b.extend(b"startxref\n%d\n%%%%EOF" % start + eol)
    if incremental:
        off = len(b)
        b.extend(b"5 0 obj\n42\nendobj\n")
        x = len(b)
        b.extend(b"xref\n5 1\n%010d 00000 n \ntrailer\n<< /Root 1 0 R /Size 6 /Prev %d >>\n"
                 b"startxref\n%d\n%%%%EOF\n" % (off, start, x))
    return bytes(b)
