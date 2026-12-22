"""Bounded classic-xref PDF parser. No decompression, scripting or rendering."""

import re
from dataclasses import dataclass


_SPACE = rb"[\x00\t\n\f\r ]"
_WS = re.compile(_SPACE + rb"+")
_COMMENT = re.compile(rb"%[^\r\n]*")
_D = rb"[\x00\t\n\f\r ()<>\[\]{}/%]"
_TOKEN = re.compile(rb"<<|>>|[\[\]()<>{}]|/?[^\x00\t\n\f\r ()<>\[\]{}/%]+|/")
_INT = re.compile(rb"[+-]?\d+")
_REAL = re.compile(rb"[+-]?(?:\d+\.\d*|\.\d+)")
_REF = re.compile(_SPACE + rb"+(\d{1,5})" + _SPACE + rb"+R(?=" + _D + rb"|$)")
_HEADER = re.compile(rb"%PDF-1\.([0-7])(?:\r\n|\n|\r)")
_EOL = re.compile(rb"(?:\r\n|\n|\r)")
_ENTRY = re.compile(rb"(\d{10}) (\d{5}) ([nf]) ?(?:\r\n|\r|\n)")
_CONTINUE = re.compile(rb"(?:\d+\s+\d+\s+obj\b|xref\b|trailer\b|startxref\b)")
_TAIL = re.compile(rb"startxref\s+\d+\s+%%EOF")
_PREV = re.compile(rb"/Prev\s+(\d+)\b")
_HEX = re.compile(rb"[0-9a-fA-F\x00\t\n\f\r ]*>")
_ESCAPE = re.compile(rb"#([0-9a-fA-F]{2})")


@dataclass(frozen=True)
class Ref:
    number: int
    generation: int


class _Parser:
    def __init__(self, c):
        self.c, self.d, self.pos = c, c.data, 0
        self.objects = {}
        self.offsets = {}
        self.streams = set()
        self.tokens = 0

    def fail(self, reason, status="Invalid"):
        self.c.reject(self.pos, reason, status)

    def skip(self, comments=True):
        while self.pos < len(self.d):
            self.c.poll()
            m = _WS.match(self.d, self.pos)
            if not m and comments:
                m = _COMMENT.match(self.d, self.pos)
            if not m:
                break
            self.pos = m.end()

    def token(self):
        self.skip()
        self.c.need(self.pos + 1)
        self.tokens += 1
        m = _TOKEN.match(self.d, self.pos)
        if self.tokens > 300_000 or (m and m.end() - self.pos > 4096):
            self.fail("PDF token budget exceeded.", "Limit reached")
        if not m:
            self.fail("Expected a PDF token.")
        self.pos = m.end()
        self.c.need(self.pos)
        return m.group()

    def expect(self, value):
        if self.token() != value:
            self.fail(f"Expected {value.decode()}.")

    def uint(self):
        n = self.token()
        if not n.isdigit() or len(n) > 12:
            self.fail("Expected a bounded unsigned integer.")
        return int(n)

    def string(self):
        depth = 1
        while depth:
            self.c.need(self.pos + 1)
            if not self.pos % 4096:
                self.c.poll()
            b = self.d[self.pos]
            self.pos += 1
            if b == 92:
                self.pos += 1
            elif b == 40:
                depth += 1
                if depth > self.c.limits.depth:
                    self.fail("PDF string nesting limit.", "Limit reached")
            elif b == 41:
                depth -= 1

    def value(self, depth=0):
        if depth > self.c.limits.depth:
            self.fail("PDF nesting limit.", "Limit reached")
        t = self.token()
        if t == b"<<":
            obj = {}
            while True:
                key = self.token()
                if key == b">>":
                    return obj
                if not key.startswith(b"/"):
                    self.fail("Expected a dictionary key.")
                key = _ESCAPE.sub(lambda m: bytes([int(m[1], 16)]), key)
                if key in obj:
                    self.fail("Duplicate dictionary key.")
                obj[key] = self.value(depth + 1)
        if t == b"[":
            items = []
            while True:
                self.skip()
                self.c.need(self.pos + 1)
                if self.d[self.pos] == 93:
                    self.pos += 1
                    return items
                items.append(self.value(depth + 1))
        if t == b"(":
            self.string()
            return None
        if t == b"<":
            m = _HEX.match(self.d, self.pos)
            if not m:
                self.fail("Invalid hex string.")
            self.pos = m.end()
            return None
        if t.startswith(b"/"):
            return _ESCAPE.sub(lambda m: bytes([int(m[1], 16)]), t)
        if _INT.fullmatch(t) and len(t) <= 20:
            m = _REF.match(self.d, self.pos) if t.isdigit() else None
            if m:
                self.pos = m.end()
                return Ref(int(t), int(m[1]))
            return int(t)
        if t in (b"null", b"true", b"false") or _REAL.fullmatch(t):
            return None
        self.fail("Malformed or unsupported object value.")

    def read_object(self):
        self.c.stage = "PDF object"
        off = self.pos
        key = Ref(self.uint(), self.uint())
        if key.number == 0 or key.generation > 65535:
            self.fail("Invalid object identifier.")
        if key in self.objects:
            self.fail("Repeated object or update.", "Unsupported")
        if len(self.objects) >= self.c.limits.objects:
            self.fail("Object budget exceeded.", "Limit reached")
        self.expect(b"obj")
        v = self.value()
        if isinstance(v, dict):
            if b"/Linearized" in v or v.get(b"/Type") in (b"/ObjStm", b"/XRef"):
                self.fail("Linearized PDF, object or xref stream.", "Unsupported")
        end = self.token()
        if end == b"stream":
            self.c.stage = "PDF stream"
            if not isinstance(v, dict):
                self.fail("Missing stream dictionary.")
            size = v.get(b"/Length")
            if isinstance(size, Ref):
                self.fail("Indirect stream length.", "Unsupported")
            eol = _EOL.match(self.d, self.pos)
            if not isinstance(size, int) or size < 0 or not eol:
                self.fail("Invalid stream length or line break.")
            self.pos = eol.end() + size
            self.c.need(self.pos)
            lb = _EOL.match(self.d, self.pos)
            if lb:
                self.pos = lb.end()
            if self.d[self.pos:self.pos + 9] != b"endstream":
                self.fail("Stream length does not locate endstream.")
            self.expect(b"endstream")
            self.streams.add(key)
            end = self.token()
        if end != b"endobj":
            self.fail("Missing endobj.")
        self.objects[key] = v
        self.offsets[key] = off

    def xref(self):
        self.c.stage = "xref"
        start = self.pos
        self.c.info.update(xref_offset=self.c.start + start, xref_relative=start)
        self.expect(b"xref")
        entries, live = set(), {}
        while True:
            self.skip()
            if self.d[self.pos:self.pos + 7] == b"trailer":
                break
            first, count = self.uint(), self.uint()
            if not count or first + count > self.c.limits.objects + 1:
                self.fail("Invalid or excessive xref subsection.", "Limit reached" if count else "Invalid")
            self.skip()
            for n in range(first, first + count):
                self.c.poll()
                m = _ENTRY.match(self.d, self.pos)
                if not m or n in entries or int(m[2]) > 65535:
                    self.fail("Invalid or duplicate xref entry.")
                entries.add(n)
                if m[3] == b"n":
                    key = Ref(n, int(m[2]))
                    if self.offsets.get(key) != int(m[1]):
                        self.fail("xref does not point to the matching object header.")
                    live[key] = int(m[1])
                elif n == 0 and int(m[2]) != 65535:
                    self.fail("Invalid xref free head.")
                self.pos = m.end()
        self.expect(b"trailer")
        self.c.stage = "trailer"
        trailer = self.value()
        if not isinstance(trailer, dict):
            self.fail("Missing trailer dictionary.")
        if any(k in trailer for k in (b"/Prev", b"/Encrypt", b"/XRefStm")):
            self.fail("Incremental, encrypted or hybrid PDF.", "Unsupported")
        if (not entries or max(entries) + 1 != len(entries) or live != self.offsets
                or trailer.get(b"/Size") != len(entries)):
            self.fail("Inconsistent xref, objects or trailer Size.")
        self.c.info["live_entries"] = len(live)
        return start, trailer.get(b"/Root")

    def pages(self, ref):
        self.c.stage = "Page tree"
        seen = set()

        def obj(key):
            self.c.poll()
            if not isinstance(key, Ref) or key in seen or key in self.streams:
                self.fail("Invalid reference, repeated node or page tree cycle.")
            seen.add(key)
            v = self.objects.get(key)
            if not isinstance(v, dict):
                self.fail("Reference does not point to a dictionary.")
            return v

        def walk(key, parent, depth):
            if depth > self.c.limits.depth:
                self.fail("Page tree depth exceeded.", "Limit reached")
            node = obj(key)
            if parent and node.get(b"/Parent") != parent:
                self.fail("Incorrect page parent.")
            if parent and node.get(b"/Type") == b"/Page":
                return 1
            kids = node.get(b"/Kids")
            if node.get(b"/Type") != b"/Pages" or not isinstance(kids, list):
                self.fail("Expected a Pages node with Kids.")
            count = sum(walk(k, key, depth + 1) for k in kids)
            if not count or node.get(b"/Count") != count:
                self.fail("Missing pages or inconsistent page count.")
            return count

        root = obj(ref)
        if root.get(b"/Type") != b"/Catalog":
            self.fail("Root is not a Catalog.")
        self.c.info["pages"] = walk(root.get(b"/Pages"), None, 0)

    def footer(self, start):
        self.c.stage = "startxref"
        self.expect(b"startxref")
        if self.uint() != start:
            self.fail("Wrong startxref offset.")
        self.c.stage = "%%EOF"
        eol = re.compile(rb"[ \t]*(?:\r\n|\r|\n)").match(self.d, self.pos)
        if not eol:
            self.c.need(self.pos + 1)
            self.fail("Expected a line break before %%EOF.")
        self.pos = eol.end()
        self.c.need(self.pos + 5)
        if self.d[self.pos:self.pos + 5] != b"%%EOF":
            self.fail("Missing %%EOF on its own line.")
        self.pos += 5
        after = (bytes(self.d[self.pos:self.pos + 2]) + self.c.lookahead)[:2]
        lb = _EOL.match(after)
        if lb:
            self.pos += lb.end()
        elif after and after[0] not in b"\0 \t\f%" and 33 <= after[0] < 127:
            self.fail("Unexpected text attached to %%EOF.")
        self.c.need(self.pos)
        end = self.pos
        self.c.info.update(boundary="%%EOF and one adjacent line ending",
                           eol=lb.group().hex() if lb else "",
                           inspected_until=self.c.start + len(self.d))
        self.skip(comments=False)
        # An independent next header is a separate candidate. A second revision
        # may not be silently carved as a complete first revision.
        while self.d[self.pos:self.pos + 1] == b"%" and self.d[self.pos:self.pos + 5] != b"%PDF-":
            self.pos = _COMMENT.match(self.d, self.pos).end()
            self.skip(comments=False)
        if _CONTINUE.match(self.d, self.pos):
            self.c.stage = "PDF continuation"
            count = 1
            for m in _TAIL.finditer(self.d, self.pos):
                self.c.poll()
                count += 1
                if count > self.c.limits.tails:
                    self.fail("Too many possible PDF tails.", "Limit reached")
            for m in _PREV.finditer(self.d, self.pos):
                self.c.poll()
                if len(m[1]) <= 12 and int(m[1]) == start:
                    self.fail("Incremental update points to this xref.", "Unsupported")
            self.fail("Possible continuation after EOF.", "Ambiguous")
        return end

    def parse(self):
        self.c.stage = "PDF header"
        self.c.need(9)
        header = _HEADER.match(self.d)
        if not header:
            self.fail("Expected PDF 1.0–1.7 and an end of line.", "Unsupported")
        self.c.info["version"] = "1." + header[1].decode()
        self.pos = header.end()
        self.skip()
        while self.d[self.pos:self.pos + 4] != b"xref":
            self.read_object()
            self.skip()
        start, root = self.xref()
        self.pages(root)
        return self.footer(start)


def check_pdf(c):
    return _Parser(c).parse()
