"""Paginated, selectable English summaries. Only common fields are rendered."""

import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QMarginsF
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF, QPageLayout,
                           QPageSize, QPainter, QPdfWriter)


NA = "Not applicable"
EMPTY = "Not recorded"
INK = "#172f46"
ACCENT = "#006d68"
MUTED = "#475e70"
RULE = "#b3c6cb"


def _value(x):
    if x is None or x == "":
        return EMPTY
    if isinstance(x, bool):
        return "Yes" if x else "No"
    if isinstance(x, int):
        return f"{x:,}"
    return "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in str(x))


def _span(pair):
    return f"[{pair[0]}, {pair[1]})" if pair else EMPTY


def _pairs(items):
    return ", ".join(f"{k} {v}" for k, v in items.items()) or "None"


def _parameters(p):
    if "volume" in p:
        v, e = p["volume"], p["entry"]
        return [("Partition slot", v["slot"]), ("Partition range", _span(v["partition_range"])),
                ("Data start / cluster bytes", f"{v['data_start']} / {v['cluster_size']}"),
                ("FAT mode", v["fat_mode"]), ("Active FAT index", NA if v["active_index"] is None else v["active_index"]),
                ("Directory entry", _span(e["range"])), ("Short name", e["short_name"]),
                ("First byte unknown", e["first_byte_unknown"]), ("Created", e["created"]),
                ("Accessed", e["accessed"]), ("Modified", e["modified"]), ("File time zone", e["time_zone"]),
                ("Allocation assumption", p["assumption"]), ("First cluster", p["first_cluster"]),
                ("Last cluster", p["last_cluster"]), ("Declared bytes", p["declared_size"]),
                ("Cluster coverage", _span(p["cluster_range_bytes"]))]
    lim = p["limits"]
    rows = [("Scan range", _span(p["scan_range"])), ("Bytes searched", p["bytes_searched"]),
            ("Formats", ", ".join(p["formats"])), ("Bytes per candidate", lim["length"]),
            ("Headers / files", f"{lim['candidates']} / {lim['files']}"),
            ("Total output limit (B)", lim["total"]),
            ("Pixels / decoded bytes", f"{lim['pixels']} / {lim['decoded']}"),
            ("PNG hints per type", lim["hints"]),
            ("PDF objects / depth / tails", f"{lim['objects']} / {lim['depth']} / {lim['tails']}")]
    if "fragments" in p:
        f = p["fragments"]
        rows.extend([("Block bytes / blocks per part", f"{f['block']} / {f['max_blocks']}"),
                     ("Window budget (B)", f["cache_bytes"]), ("Pair / join limits", f"{f['max_pairs']} / {f['max_trials']}")])
    return rows


def _findings(c):
    r, f, n = c["run"], c["findings"], c["counts"]
    rows = [("Run status", r["status"]), ("Failure stage", r["failure_stage"] or NA),
            ("Reason", r["reason"] or NA), ("Original comparison", r["original_comparison"])]
    for key, label in (("hit_count", "Signature hits"), ("passed_count", "Checks passed"),
                       ("output_count", "Files published"), ("output_bytes", "Published bytes")):
        rows.append((label, n[key] if n[key] is not None else NA))
    if "planned_range" in f:
        rows.append(("Planned file range", _span(f["planned_range"])))
        for fat in f["fat_checks"] or []:
            rows.append((f"FAT {fat['fat']} free / checked",
                         f"{fat['free']} / {fat['checked']}   {_span(fat['range'])}"))
            bad = fat.get("first_nonzero")
            if bad:
                a = bad["offset"]
                rows.append(("Occupied cluster", f"{bad['cluster']}   [{a}, {a+4})   {bad['raw']}"))
        for key, label in (("scan_diagnostic", "Scan diagnostic"), ("output_error", "Output error")):
            if f[key] and f[key] != r["reason"]:
                rows.append((label, f[key]))
    else:
        rows.append(("Candidate results", _pairs(f["by_status"])))
        if f["global_stop"]:
            rows.append(("Global stop", _pairs(f["global_stop"])))
        if n["hit_count"] == 0 and r["status"] == "Completed":
            rows.append(("Observation", "No signatures were found in the searched range."))
        if n["trial_count"] is not None:
            rows.extend([("Header and tail pairs", n["pair_count"]), ("Continuous PNG checks", n["continuous_checks"]),
                         ("Join attempts", n["trial_count"]), ("All PNG checks", n["png_checks"]),
                         ("Rejected joins by stage", _pairs(f["rejected_by_stage"])),
                         ("Interrupted joins", f["interrupted"]), ("Unchecked headers", len(f["unchecked_heads"]))])
    return rows


def _diagnostic(f):
    t = f["selected_trial"]
    d = t.get("details", {})
    rows = [("Candidate / join", f"{t['candidate_id']} / {t['trial']}"),
            ("Join result", t["status"]), ("Join stage", t["stage"]), ("Join reason", t.get("reason") or NA),
            ("Join source 1", _span(t["source_ranges"][0])), ("Join source 2", _span(t["source_ranges"][1]))]
    for key, label in (("logical_error_offset", "Logical error offset"), ("physical_error_offset", "Image error offset"),
                       ("exclusive_end", "Exclusive end")):
        if t.get(key) is not None:
            rows.append((label, str(t[key])))
    if d.get("crc_source_ranges"):
        rows.extend([("Chunk", d["chunk"]), ("Logical CRC range", _span(d["logical_crc_range"])),
                     ("Image CRC range", " + ".join(map(_span, d["crc_source_ranges"]))),
                     ("Stored CRC", d["stored_crc"]), ("Computed CRC", d["computed_crc"])])
    prev = f["contiguous_check"]
    rows.append(("Continuous check", f"{prev['status']} / {prev['stage']}"))
    if prev.get("error_offset") is not None:
        rows.append(("Continuous error offset", str(prev["error_offset"])))
    if prev["stage"] == "CRC":
        rows.append(("Continuous CRC values", f"Stored {prev['details']['stored_crc']}   Computed {prev['details']['computed_crc']}"))
    return rows


def _interpret(c):
    lines = ["Digest values describe the analysis and its output checks. Export did not read the image or files again.",
             "Offsets are zero-based bytes. Each range includes its start and excludes its end."]
    if "entry" in c["parameters"]:
        lines.append("Free clusters alone cannot establish the original allocation or whether the contents were overwritten.")
    if "fragments" in c["parameters"]:
        lines.append("The search stops at the first valid join per header. Other joins may also be valid.")
    if c["run"]["status"] == "Incomplete":
        lines.append("A limit interrupted the search. Additional candidates may exist.")
    if c["image"]["verification"] != "Match":
        lines.append("This run did not confirm image integrity. Treat the observations as unverified.")
    lines.append("These observations do not establish the identity of a user or a time of deletion.")
    return lines


class _Page:
    """Coordinates are physical pixels at 144 dpi. Heights come from the actual font."""

    def __init__(self, writer, painter, run_id, poll):
        self.writer, self.p, self.run_id, self.poll = writer, painter, run_id, poll
        self.width, self.bottom = writer.width(), writer.height() - 104
        self.left, self.right, self.value_x = 73, self.width - 73, 390
        self.number = 0
        self.fonts = {}
        self.page()

    def font(self, size=19, bold=False, mono=False):
        key = size, bold, mono
        if key not in self.fonts:
            f = QFont()
            f.setFamilies(["Consolas" if mono else "Segoe UI", "Microsoft YaHei", "Arial"])
            f.setPixelSize(size)
            f.setBold(bold)
            self.fonts[key] = (f, QFontMetricsF(f, self.writer))
        return self.fonts[key]

    def text(self, x, y, string, size=19, bold=False, color=INK, mono=False):
        self.p.setPen(QColor(color))
        self.p.setFont(self.font(size, bold, mono)[0])
        self.p.drawText(int(x), int(y), string)

    def line(self, y, strong=False):
        self.p.fillRect(self.left, int(y), self.right-self.left, 2 if strong else 1,
                        QColor(INK if strong else RULE))

    def page(self):
        self.poll()
        if self.number and not self.writer.newPage():
            raise OSError("Cannot start a PDF page.")
        self.number += 1
        self.text(self.left, 65, "ForensicScope", 23, True, ACCENT)
        self.text(self.right-218, 65, "DIGITAL FORENSICS", 19, True, MUTED)
        self.line(85, True)
        self.text(self.left, 146, "Forensic Examination Summary", 38, True)
        self.line(self.bottom+12)
        self.text(self.left, self.bottom+49, "Run  " + self.run_id, 17, False, MUTED, True)
        self.text(self.right-100, self.bottom+49, f"Page {self.number}", 17, True, ACCENT)
        self.y = 167

    def wrap(self, string, width, mono=False):
        fm = self.font(19, False, mono)[1]
        # Use measured prefixes. Even a single unbroken name can span multiple lines.
        while string:
            self.poll()
            low, high = 0, min(len(string), 256)
            while low < high:
                mid = (low + high + 1)//2
                if fm.horizontalAdvance(string[:mid]) <= width - 5:
                    low = mid
                else:
                    high = mid - 1
            cut = max(1, low)
            if cut < len(string) and not mono:
                space = string.rfind(" ", 0, cut)
                if space > cut // 2:
                    cut = space + 1
            yield string[:cut]
            string = string[cut:]

    def section(self, title):
        self.text(self.left, self.y+29, title, 24, True, ACCENT)
        self.line(self.y+44, True)
        self.y += 46

    def table(self, title, blocks):
        # Reserve the first block together with its heading. Repeat it on overflow.
        fresh = True
        for block in blocks:
            self.poll()
            rows = []
            for label, value in block:
                mono = "SHA-256" in label or label in ("Run ID", "Export ID")
                wrapped = list(self.wrap(_value(value), self.right-self.value_x, mono))
                rows.append((label, wrapped, mono))
            needed = sum(30*len(lines) for _, lines, _ in rows)+6
            if self.y + (46 if fresh else 0) + min(needed, self.bottom-220) > self.bottom:
                if not fresh:
                    self.line(self.y, True)
                if self.y > 167:
                    self.page()
                fresh = True
            if fresh:
                self.section(title)
                fresh = False
            else:
                self.line(self.y)
            for label, lines, mono in rows:
                for i, string in enumerate(lines):
                    continued = self.y + 36 > self.bottom
                    if continued:
                        self.line(self.y, True)
                        self.page()
                        self.section(title)
                    if i == 0 or continued:
                        self.text(self.left, self.y+22, label if not i else "Continued", 18, True, MUTED)
                    self.text(self.value_x, self.y+22, string, 19, False, INK, mono)
                    self.y += 30
        self.line(self.y, True)
        self.y += 18

    def notes(self, items):
        lines = [line for item in items for line in self.wrap(item, self.right-self.left)]
        if self.y + 58 + 30*len(lines) > self.bottom:
            self.page()
        self.section("Interpretation")
        for line in lines:
            self.text(self.left, self.y+24, line)
            self.y += 30


def _draw(doc, c):
    x, case, r, img = c["export"], c["case"], c["run"], c["image"]
    rows = [("Case reference", case["reference"]), ("Case ID", case["case_id"]),
            ("Case source", case["source"]), ("Analyst", case["analyst"]), ("Prepared by", x["prepared_by"]),
            ("Run ID", r["run_id"]), ("Export ID", x["export_id"]), ("Method", r["method"]),
            ("Started UTC", r["started_utc"]), ("Ended UTC", r["ended_utc"]),
            ("Exported UTC", x["exported_utc"]), ("Record source", x["record_source"])]
    if x["warning"]:
        rows.append(("Record warning", x["warning"]))
    doc.table("Case and run", [rows])
    doc.table("Image verification", [[("Image name", img["name"]), ("Image ID", img["image_id"]),
        ("Baseline bytes", img["size"]), ("Baseline UTC", img["baseline_utc"]),
        ("Baseline SHA-256", img["baseline_sha256"]), ("Bytes read", img["bytes_read"]),
        ("Stable bytes read", img["size_read"]), ("Verified UTC", img["verified_utc"]),
        ("Current SHA-256", img["sha256"]), ("Verification", img["verification"])]])
    doc.table("Method and parameters", [_parameters(c["parameters"])])
    doc.page()
    doc.table("Findings", [_findings(c)])
    if c["findings"]["selected_trial"]:
        doc.table("Inspected join", [_diagnostic(c["findings"])])
    files = []
    for a in c["artifacts"]:
        item = [("File", a["artifact_id"]), ("Candidate", a["candidate_id"]), ("File name", a["name"]),
                ("Check", a["check"]), ("File bytes", a["size"])]
        item.extend((f"Source {i}", _span(span)) for i, span in enumerate(a["source_ranges"], 1))
        if a["accepted_trial"]:
            item.append(("First valid join", a["accepted_trial"]))
        item.append(("File SHA-256", a["sha256"]))
        files.append(item)
    doc.table("Published files", files or [[("Publication", "No files were published.")]])
    doc.notes(_interpret(c))


def _prepare_fonts():
    # Windows offscreen Qt can start with a box-only font engine. Its QPainter
    # still reports success, so a valid PDF header and page count are insufficient.
    if os.name == "nt" and not QFontDatabase.families() and os.environ.get("SystemRoot"):
        folder = Path(os.environ["SystemRoot"])/"Fonts"
        for filename in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf", "msyh.ttc"):
            QFontDatabase.addApplicationFont(str(folder/filename))
    metrics = QFontMetricsF(QFont("Segoe UI"))
    if not all(metrics.inFontUcs4(ord(c)) for c in "ForensicScope 0123456789"):
        raise OSError("No usable PDF text font. Install a font or configure QT_QPA_FONTDIR.")


def render_pdf(common, poll=lambda: None):
    _prepare_fonts()
    storage = QByteArray()
    buffer = QBuffer(storage)
    if not buffer.open(QIODevice.WriteOnly):
        raise OSError("PDF buffer unavailable.")
    writer = QPdfWriter(buffer)
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(144)
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
    writer.setTitle("Forensic Examination Summary")
    writer.setCreator("ForensicScope")
    painter = QPainter()
    if not painter.begin(writer):
        raise OSError("PDF painter unavailable.")
    try:
        doc = _Page(writer, painter, common["run"]["run_id"], poll)
        _draw(doc, common)
        pages = doc.number
        del doc
    finally:
        ok = painter.end()
    del writer
    buffer.close()
    if not ok:
        raise OSError("PDF rendering failed.")
    poll()
    return bytes(storage), pages
