"""Shared bounded input and evidence for standalone format validators."""

from dataclasses import dataclass


MIB = 1 << 20
SIGNATURES = {"PNG": b"\x89PNG\r\n\x1a\n", "JPEG": b"\xff\xd8\xff", "PDF": b"%PDF-"}
IEND = b"\0\0\0\0IEND\xaeB\x60\x82"
PASSED = {"PNG": "Structure checked", "JPEG": "Decoded", "PDF": "Parsed"}


@dataclass(frozen=True)
class Limits:
    length: int = 16 * MIB
    candidates: int = 4096
    files: int = 128
    total: int = 256 * MIB
    pixels: int = 16_777_216
    decoded: int = 64 * MIB
    hints: int = 4096
    objects: int = 10_000
    depth: int = 64
    tails: int = 32

    def __post_init__(self):
        if min(vars(self).values()) < 1 or self.length > 64 * MIB or self.depth > 64:
            raise ValueError("Invalid carving budget.")


class Rejected(Exception):
    """An expected candidate rejection. Cancellation and implementation errors propagate."""


class Check:
    def __init__(self, data, start, eof, limits, poll):
        self.data = memoryview(data)[:limits.length]
        self.lookahead = bytes(data[limits.length:limits.length + 2])
        self.start = start
        self.eof = eof and not self.lookahead
        self.limits = limits
        self.poll = poll
        self.info = {}
        self.consumed = 0
        self.stage = "Signature"

    def reject(self, pos, reason, status="Invalid"):
        self.status = status
        self.reason = reason
        self.offset = self.start + min(pos, len(self.data))
        raise Rejected

    def need(self, end):
        if end > len(self.data):
            self.consumed = len(self.data)
            if self.eof:
                self.reject(len(self.data), f"Missing or incomplete {self.stage} at image end.", "Truncated")
            self.reject(len(self.data), f"{self.stage} exceeds the candidate window.", "Limit reached")
        self.consumed = max(self.consumed, end)

    def dimensions(self, width, height, size, pos):
        self.info.update(width=width, height=height)
        if not width or not height:
            self.reject(pos, "Empty image dimension.")
        if width * height > self.limits.pixels or size > self.limits.decoded:
            self.reject(pos, "Image dimensions exceed the decoding budget.", "Limit reached")


def validate(fmt, data, *, start=0, eof=True, limits=Limits(), poll=lambda: None):
    """Accept a contiguous byte view plus at most two bytes of PDF lookahead."""
    c = Check(data, start, eof, limits, poll)
    try:
        poll()
        sig = SIGNATURES[fmt]
        c.need(len(sig))
        if c.data[:len(sig)] != sig:
            c.reject(0, "Wrong signature.")
        if fmt == "PNG":
            if __package__:
                from .png_validator import check_png
            else:
                from png_validator import check_png
            length = check_png(c)
        elif fmt == "JPEG":
            if __package__:
                from .jpeg_validator import check_jpeg
            else:
                from jpeg_validator import check_jpeg
            length = check_jpeg(c)
        else:
            if __package__:
                from .pdf_validator import check_pdf
            else:
                from pdf_validator import check_pdf
            length = check_pdf(c)
        c.need(length)
        status, reason, offset = PASSED[fmt], None, None
    except Rejected:
        length = None
        status, reason, offset = c.status, c.reason, c.offset
    finally:
        # A recursive page-tree walk can keep the parser alive until cyclic GC.
        c.data.release()
    return {"status": status, "stage": c.stage, "reason": reason, "error_offset": offset,
            "consumed": c.consumed, "length": length, "end": start + length if length else None,
            "details": c.info}
