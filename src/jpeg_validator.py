"""Locate EOI in a JPEG marker stream, then decode precisely that stream."""

import re
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImageReader


_FF = re.compile(b"\xff")
_SOF = set(range(0xc0, 0xd0)) - {0xc4, 0xc8, 0xcc}


def jpeg_available():
    return b"jpeg" in map(bytes, QImageReader.supportedImageFormats())


def _marker(c, pos, entropy):
    """Return marker, marker position and position after code."""
    start = pos
    c.stage = "EOI" if entropy else "JPEG marker"
    samples = False
    while True:
        c.poll()
        if entropy:
            m = _FF.search(c.data, pos, pos + 65536)
            if not m:
                pos = min(len(c.data), pos + 65536)
                c.need(pos + 1)
                continue
            pos = m.start()
            samples |= pos > start
        c.need(pos + 2)
        if c.data[pos] != 255:
            c.reject(pos, "Expected a marker prefix.")
        while c.data[pos + 1] == 255:
            pos += 1
            if not pos % 4096:
                c.poll()
            c.need(pos + 2)
        code = c.data[pos + 1]
        if entropy and (code == 0 or 0xd0 <= code <= 0xd7):
            samples |= code == 0
            pos += 2
            start = pos
            continue
        if entropy and not samples:
            c.reject(pos, "Empty entropy-coded scan.")
        return code, pos, pos + 2


def _segments(c):
    pos, scans, entropy = 2, 0, False
    components = set()
    while True:
        code, marker, pos = _marker(c, pos, entropy)
        entropy = False
        c.info.update(marker=f"FF {code:02X}", marker_offset=c.start + marker)
        if code == 0xd9:
            if not scans:
                c.reject(marker, "EOI before a scan.")
            c.info.update(scans=scans, boundary="EOI at a marker boundary")
            return pos
        if code in (0, 0xd8) or 0xd0 <= code <= 0xd7:
            c.reject(marker, "Unexpected marker outside entropy data.")
        if code not in (0xc0, 0xc2, 0xc4, 0xda, 0xdb, 0xdd, 0xfe) and not 0xe0 <= code <= 0xef:
            c.reject(marker, "Unsupported JPEG coding process or marker.", "Unsupported")
        c.stage = "JPEG segment"
        c.need(pos + 2)
        size = int.from_bytes(c.data[pos:pos + 2], "big")
        if size < 2:
            c.reject(pos, "Segment length is smaller than its length field.")
        c.need(pos + size)
        data = c.data[pos + 2:pos + size]
        if code in _SOF:
            c.stage = "SOF"
            if components or len(data) < 6 or not data[5] or size != 8 + 3 * data[5]:
                c.reject(marker, "Invalid frame header.")
            if data[0] != 8:
                c.reject(marker, "Only 8-bit JPEG is supported.", "Unsupported")
            h = int.from_bytes(data[1:3], "big")
            w = int.from_bytes(data[3:5], "big")
            c.dimensions(w, h, w * h * 4, marker)
            c.info["progressive"] = code == 0xc2
            for i in range(6, len(data), 3):
                ident, samp, table = data[i:i + 3]
                if (ident in components or not 1 <= samp >> 4 <= 4
                        or not 1 <= samp & 15 <= 4 or table > 3):
                    c.reject(marker, "Invalid frame component.")
                components.add(ident)
        elif code == 0xda:
            c.stage = "SOS"
            if len(data) < 4 or not 1 <= data[0] <= 4 or size != 6 + 2 * data[0]:
                c.reject(marker, "Invalid scan header.")
            ids = set(data[1:-3:2])
            if len(ids) != data[0] or not ids <= components:
                c.reject(marker, "Missing SOF or unmatched scan components.")
            if any(max(b >> 4, b & 15) > 3 for b in data[2:-3:2]):
                c.reject(marker, "Invalid entropy table selection.")
            a, b, approx = data[-3:]
            if c.info["progressive"]:
                if (not a <= b <= 63 or (a == 0 and b) or (a and data[0] != 1)
                        or (approx >> 4) not in (0, (approx & 15) + 1)):
                    c.reject(marker, "Invalid progressive scan.")
            elif (a, b, approx) != (0, 63, 0):
                c.reject(marker, "Invalid baseline scan.")
            scans += 1
            entropy = True
        elif code == 0xdd and size != 4:
            c.reject(marker, "Invalid restart interval.")
        pos += size


def check_jpeg(c):
    length = _segments(c)
    c.stage = "JPEG decode"
    c.poll()
    if not jpeg_available():
        c.reject(0, "Qt JPEG plugin unavailable.", "Unsupported")
    buffer = QBuffer()
    buffer.setData(QByteArray(bytes(c.data[:length])))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"jpeg")
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(False)
    c.poll()
    image = reader.read()
    c.poll()
    if image.isNull() or (image.width(), image.height()) != (c.info["width"], c.info["height"]):
        c.reject(0, "JPEG decoding failed or dimensions disagree with SOF.")
    if image.sizeInBytes() > c.limits.decoded:
        c.reject(0, "Decoded image exceeds budget.", "Limit reached")
    c.info.update(decoded_width=image.width(), decoded_height=image.height(),
                  decoded_bytes=image.sizeInBytes())
    return length
