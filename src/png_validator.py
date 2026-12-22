"""Static non-interlaced PNG. No filesystem or Qt dependencies."""

import struct
import zlib


_MODES = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)),
          4: (2, (8, 16)), 6: (4, (8, 16))}


class _Rows:
    def __init__(self, c, pos, header):
        w, h, depth, mode, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
        if (mode not in _MODES or depth not in _MODES[mode][1] or compression or filtering
                or interlace > 1 or max(w, h) > 0x7fffffff):
            c.reject(pos, "Invalid IHDR fields.")
        if interlace:
            c.reject(pos, "Interlaced PNG.", "Unsupported")
        self.mode, self.depth = mode, depth
        self.stride = 1 + (w * depth * _MODES[mode][0] + 7) // 8
        self.expected = self.stride * h
        c.dimensions(w, h, self.expected, pos)
        c.info.update(depth=depth, color_type=mode, expected_bytes=self.expected)
        self.stream = zlib.decompressobj()
        self.count = 0

    def feed(self, c, data, pos):
        c.stage = "IDAT decompression"
        for i in range(0, len(data), 32768):
            src = data[i:i + 32768]
            while src:
                c.poll()
                try:
                    out = self.stream.decompress(src, min(65536, self.expected - self.count + 1))
                except zlib.error:
                    c.reject(pos + i, "IDAT zlib error in this input block.")
                if self.stream.unused_data or self.count + len(out) > self.expected:
                    c.reject(pos + i, "Extra compressed or decompressed data.")
                first = -self.count % self.stride
                if any(v > 4 for v in out[first::self.stride]):
                    c.stage = "Row filter"
                    c.reject(pos + i, "Invalid PNG filter value in decoded rows.")
                self.count += len(out)
                src = self.stream.unconsumed_tail


def check_png(c):
    pos, rows, palette, idat, closed = 8, None, False, 0, False
    while True:
        c.poll()
        c.stage = "IEND" if idat and pos == len(c.data) else "PNG chunk"
        c.need(pos + 8)
        size, kind = struct.unpack_from(">I4s", c.data, pos)
        name = kind.decode("ascii", "replace")
        c.info.update(chunk=name, chunk_offset=c.start + pos)
        if size > 0x7fffffff or not kind.isalpha() or not kind[2:3].isupper():
            c.reject(pos, "Invalid chunk length or type.")
        end = pos + size + 12
        c.stage = name
        c.need(end)
        data = c.data[pos + 8:end - 4]
        stored = struct.unpack_from(">I", c.data, end - 4)[0]
        crc = zlib.crc32(kind)
        for i in range(0, size, 65536):
            c.poll()
            crc = zlib.crc32(data[i:i + 65536], crc)
        if stored != crc:
            c.info.update(stored_crc=f"{stored:08X}", computed_crc=f"{crc:08X}")
            c.stage = "CRC"
            c.reject(end - 4, f"{name} CRC mismatch.")
        if rows is None and kind != b"IHDR":
            c.reject(pos, "IHDR must be first.")
        if kind == b"IHDR":
            if rows or size != 13:
                c.reject(pos, "Missing, duplicated or malformed IHDR.")
            rows = _Rows(c, pos + 8, data)
        elif kind == b"PLTE":
            if (palette or idat or rows.mode in (0, 4) or not 0 < size <= 768 or size % 3
                    or (rows.mode == 3 and size // 3 > 1 << rows.depth)):
                c.reject(pos, "Invalid PLTE size or placement.")
            palette = True
        elif kind == b"IDAT":
            if closed or (rows.mode == 3 and not palette):
                c.reject(pos, "Nonconsecutive IDAT or missing palette.")
            if not idat:
                c.info["first_idat_crc"] = f"{crc:08X}"
            idat += 1
            rows.feed(c, data, pos + 8)
        elif kind == b"IEND":
            if not idat or size:
                c.reject(pos, "Missing IDAT or non-empty IEND.")
            if not rows.stream.eof or rows.count != rows.expected:
                c.stage = "IDAT decompression"
                c.reject(pos, "Incomplete zlib stream or wrong row length.")
            c.info.update(idat_count=idat, decoded_bytes=rows.count, boundary="IEND with valid CRC")
            return end
        elif kind in (b"acTL", b"fcTL", b"fdAT") or kind[0:1].isupper():
            c.reject(pos, f"Unsupported PNG chunk {name}.", "Unsupported")
        elif idat:
            closed = True
        pos = end
