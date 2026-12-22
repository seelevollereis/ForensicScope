"""Compare disk PDFs, JSON logs, raw runs and byte checks in an independent interpreter."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import importlib.metadata
import json
from pathlib import Path
import re
import sys

from pypdf import PdfReader
import pypdfium2 as pdfium


EXPECTED = {
    "E01": ("Match", "Extracted", 1), "E02": ("Match", "Rejected", 0),
    "E03": ("Match", "Completed", 3), "E04": ("Match", "Completed", 1),
    "E06": ("Mismatch", "Failed", 0), "E07_plan": ("Not started", "Rejected", 0),
    "E07_read": ("Not verified", "Cancelled", 0), "E07_cancel": ("Match", "Cancelled", 0),
    "E07_limit": ("Match", "Incomplete", 0), "E07_setup": ("Not started", "Failed", 0),
    "E07_manifest": ("Match", "Failed", 0), "E09_files": ("Match", "Completed", 128),
    "E09_trials": ("Match", "Completed", 0), "E09_text": ("Not verified", "Failed", 0),
    **{f"E05_{name}": ("Match", "Completed", 0) for name in ("crc", "first", "none", "empty")},
    **{f"E08_{name}": ("Match", "Completed", 1) for name in ("empty", "author", "manual", "bound")},
    "E10_control": ("Match", "Completed", 1), "E10_retry": ("Match", "Completed", 1),
}
MISSING = "<missing>"
NA = "Not applicable"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, f"Duplicate JSON key {key}")
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def safe(root, relative):
    check(not Path(relative).is_absolute(), "Expected a relative evidence path")
    path = (root/relative).resolve(strict=True)
    check(path.is_relative_to(root), "Evidence path escaped capture directory")
    return path


def fingerprint(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Audit:
    def __init__(self, case):
        self.case = case
        self.values = []
        self.differences = []

    def eq(self, label, expected, actual):
        item = dict(field=label, expected=expected, actual=actual)
        self.values.append(item)
        if type(expected) is not type(actual) or expected != actual:
            self.differences.append(item)

    def compare(self, prefix, expected, actual):
        if isinstance(expected, dict) and isinstance(actual, dict):
            self.eq(prefix+".keys", sorted(expected), sorted(actual))
            for k in expected:
                self.compare(prefix+"."+k, expected[k], actual.get(k, MISSING))
        elif isinstance(expected, list) and isinstance(actual, list):
            self.eq(prefix+".count", len(expected), len(actual))
            for i, v in enumerate(expected):
                self.compare(f"{prefix}[{i}]", v, actual[i] if i < len(actual) else MISSING)
        else:
            self.eq(prefix, expected, actual)


def independent_values(r, item):
    """Derive expected fields from the analysis, original inputs and publication metadata."""
    user, bound = item["input"], item["binding"]
    f4 = "entry" in r
    method = "F4 FAT32 deleted-file recovery" if f4 else r["method"]
    c = {"export": {"export_id": user["export_id"], "exported_utc": user["exported_utc"],
                    "record_source": "Saved run" if item["saved_run"] else "Memory only",
                    "prepared_by": user["prepared_by"].strip() or None, "warning": item["warning"]},
         "case": {"source": "Not recorded", "case_id": None, "analyst": None, "reference": None},
         "run": {"method": method}, "image": {**r["image"], "image_id": None},
         "artifacts": [], "findings": {"selected_trial": None}}
    if bound:
        c["case"].update(source="Bound to run", reference=bound["reference"],
                         case_id=bound["case_id"], analyst=bound["analyst"])
        c["image"]["image_id"] = bound["image_id"]
    elif user["reference"].strip():
        c["case"].update(source="Provided at export", reference=user["reference"].strip())
    for key in ("run_id", "started_utc", "ended_utc", "status", "reason", "failure_stage", "original_comparison"):
        c["run"][key] = r[key]
    f = c["findings"]
    rows = {x["id"]: x for x in r.get("candidates", [])}
    if f4:
        keys = ("volume", "entry", "first_cluster", "last_cluster", "cluster_range_bytes",
                "assumption", "declared_size")
        for k in ("planned_range", "fat_checks", "scan_diagnostic", "output_error"):
            f[k] = r[k]
    else:
        keys = ("formats", "limits", "scan_range", "bytes_searched")
        f.update(by_status=dict(Counter(q["status"] for q in r["candidates"])), global_stop=r["global_stop"])
    c["parameters"] = {k: r[k] for k in keys}
    n = {"hit_count": None if f4 else len(rows), "passed_count": r.get("passed_count"),
         "output_count": len(r["outputs"]), "output_bytes": sum(x["size"] for x in r["outputs"]),
         "continuous_checks": None, "pair_count": None, "trial_count": None, "png_checks": None}
    c["counts"] = n
    if "fragments" in r:
        info = r["fragments"]
        c["parameters"]["fragments"] = info["options"]
        attempts = sum(len(row.get("trials", [])) for row in rows.values())
        n.update(continuous_checks=info["continuous_checks"], pair_count=info["pair_count"],
                 trial_count=attempts, png_checks=info["continuous_checks"]+attempts)
        f.update(first_valid_only=True, rejected_by_stage=info["rejected_by_stage"],
                 interrupted=info["interrupted"], unchecked_heads=info["unchecked_heads"])
    if user["selection"]:
        candidate, trial = user["selection"]
        row = rows[candidate]
        selected, = [x for x in row["trials"] if x["trial"] == trial]
        f.update(selected_trial={**selected, "candidate_id": candidate},
                 contiguous_check=row["contiguous_check"])
    for i, out in enumerate(r["outputs"]):
        key = f"s{r['volume']['slot']}-e{r['entry']['range'][0]}" if f4 else out["candidate_id"]
        checks = {} if f4 else rows[key]
        c["artifacts"].append({
            "artifact_id": i+1, "candidate_id": key, "check": r["status"] if f4 else checks["status"],
            "accepted_trial": checks.get("accepted_trial"), "size": out["size"], "name": out["name"],
            "sha256": out["sha256"], "source_ranges": [out["source_range"]] if f4 else out["source_ranges"]})
    return c


def visible_expected(c):
    """Ordered reader's checklist. File numbers and range order are significant."""
    rows = []
    run, meta, case, img = (c[k] for k in ("run", "export", "case", "image"))
    n, p, f = (c[k] for k in ("counts", "parameters", "findings"))

    def group(name, pairs):
        rows.extend([name, label, shown(value)] for label, value in pairs)

    def span(pair):
        return "[%d, %d)" % tuple(pair) if pair else None

    def pairs(mapping):
        return ", ".join(f"{k} {v}" for k, v in mapping.items()) or "None"

    group("Case and run", [
        ("Case reference", case["reference"]), ("Case ID", case["case_id"]), ("Case source", case["source"]),
        ("Analyst", case["analyst"]), ("Prepared by", meta["prepared_by"]), ("Run ID", run["run_id"]),
        ("Export ID", meta["export_id"]), ("Method", run["method"]), ("Started UTC", run["started_utc"]),
        ("Ended UTC", run["ended_utc"]), ("Exported UTC", meta["exported_utc"]), ("Record source", meta["record_source"])])
    if meta["warning"]:
        group("Case and run", [("Record warning", meta["warning"])])
    group("Image verification", [(label, img[key]) for label, key in (
        ("Image name", "name"), ("Image ID", "image_id"), ("Baseline bytes", "size"),
        ("Baseline UTC", "baseline_utc"), ("Baseline SHA-256", "baseline_sha256"),
        ("Bytes read", "bytes_read"), ("Stable bytes read", "size_read"), ("Verified UTC", "verified_utc"),
        ("Current SHA-256", "sha256"), ("Verification", "verification"))])
    method = "Method and parameters"
    if "entry" in p:
        v, e = p["volume"], p["entry"]
        group(method, [("Partition slot", v["slot"]), ("Partition range", span(v["partition_range"])),
                       ("Data start / cluster bytes", "%d / %d" % (v["data_start"], v["cluster_size"])),
                       ("FAT mode", v["fat_mode"]), ("Active FAT index", NA if v["active_index"] is None else v["active_index"]),
                       ("Directory entry", span(e["range"])), ("Short name", e["short_name"]),
                       ("First byte unknown", e["first_byte_unknown"]), ("Created", e["created"]),
                       ("Accessed", e["accessed"]), ("Modified", e["modified"]), ("File time zone", e["time_zone"]),
                       ("Allocation assumption", p["assumption"]), ("First cluster", p["first_cluster"]),
                       ("Last cluster", p["last_cluster"]), ("Declared bytes", p["declared_size"]),
                       ("Cluster coverage", span(p["cluster_range_bytes"]))])
    else:
        lim = p["limits"]
        group(method, [("Scan range", span(p["scan_range"])), ("Bytes searched", p["bytes_searched"]),
                       ("Formats", ", ".join(p["formats"])), ("Bytes per candidate", lim["length"]),
                       ("Headers / files", "%d / %d" % (lim["candidates"], lim["files"])),
                       ("Total output limit (B)", lim["total"]),
                       ("Pixels / decoded bytes", "%d / %d" % (lim["pixels"], lim["decoded"])),
                       ("PNG hints per type", lim["hints"]),
                       ("PDF objects / depth / tails", "%d / %d / %d" % (lim["objects"], lim["depth"], lim["tails"]))])
        if "fragments" in p:
            opt = p["fragments"]
            group(method, [("Block bytes / blocks per part", "%d / %d" % (opt["block"], opt["max_blocks"])),
                           ("Window budget (B)", opt["cache_bytes"]),
                           ("Pair / join limits", "%d / %d" % (opt["max_pairs"], opt["max_trials"]))])
    group("Findings", [("Run status", run["status"]), ("Failure stage", run["failure_stage"] or NA),
                       ("Reason", run["reason"] or NA), ("Original comparison", run["original_comparison"]),
                       ("Signature hits", NA if n["hit_count"] is None else n["hit_count"]),
                       ("Checks passed", NA if n["passed_count"] is None else n["passed_count"]),
                       ("Files published", n["output_count"]), ("Published bytes", n["output_bytes"])])
    if "entry" in p:
        group("Findings", [("Planned file range", span(f["planned_range"]))])
        for record in f["fat_checks"] or []:
            group("Findings", [("FAT %d free / checked" % record["fat"],
                                "%d / %d %s" % (record["free"], record["checked"], span(record["range"])))])
            z = record.get("first_nonzero")
            if z:
                group("Findings", [("Occupied cluster", "%d %s %s" %
                                    (z["cluster"], span([z["offset"], z["offset"]+4]), z["raw"]))])
        for key, label in (("scan_diagnostic", "Scan diagnostic"), ("output_error", "Output error")):
            if f[key] and f[key] != run["reason"]:
                group("Findings", [(label, f[key])])
    else:
        group("Findings", [("Candidate results", pairs(f["by_status"]))])
        if f["global_stop"]:
            group("Findings", [("Global stop", pairs(f["global_stop"]))])
        if n["hit_count"] == 0 and run["status"] == "Completed":
            group("Findings", [("Observation", "No signatures were found in the searched range.")])
        if "fragments" in p:
            group("Findings", [("Header and tail pairs", n["pair_count"]),
                               ("Continuous PNG checks", n["continuous_checks"]), ("Join attempts", n["trial_count"]),
                               ("All PNG checks", n["png_checks"]), ("Rejected joins by stage", pairs(f["rejected_by_stage"])),
                               ("Interrupted joins", f["interrupted"]), ("Unchecked headers", len(f["unchecked_heads"]))])
    if f["selected_trial"]:
        s, t = f["selected_trial"], f["contiguous_check"]
        title = "Inspected join"
        group(title, [("Candidate / join", "%d / %d" % (s["candidate_id"], s["trial"])),
                      ("Join result", s["status"]), ("Join stage", s["stage"]), ("Join reason", s["reason"] or NA),
                      ("Join source 1", span(s["source_ranges"][0])), ("Join source 2", span(s["source_ranges"][1]))])
        for key, label in (("logical_error_offset", "Logical error offset"), ("physical_error_offset", "Image error offset"),
                           ("exclusive_end", "Exclusive end")):
            if s.get(key) is not None:
                group(title, [(label, str(s[key]))])
        d = s.get("details", {})
        if "crc_source_ranges" in d:
            group(title, [("Chunk", d["chunk"]), ("Logical CRC range", span(d["logical_crc_range"])),
                          ("Image CRC range", " + ".join(span(x) for x in d["crc_source_ranges"])),
                          ("Stored CRC", d["stored_crc"]), ("Computed CRC", d["computed_crc"])])
        group(title, [("Continuous check", t["status"]+" / "+t["stage"])])
        if t.get("error_offset") is not None:
            group(title, [("Continuous error offset", str(t["error_offset"]))])
        if t["stage"] == "CRC":
            group(title, [("Continuous CRC values", "Stored %s Computed %s" %
                           (t["details"]["stored_crc"], t["details"]["computed_crc"]))])
    for a in c["artifacts"]:
        entries = [("File", a["artifact_id"]), ("Candidate", a["candidate_id"]), ("File name", a["name"]),
                   ("Check", a["check"]), ("File bytes", a["size"])]
        entries.extend(("Source %d" % (i+1), span(x)) for i, x in enumerate(a["source_ranges"]))
        if a["accepted_trial"] is not None:
            entries.append(("First valid join", a["accepted_trial"]))
        group("Published files", entries+[("File SHA-256", a["sha256"])])
    if not c["artifacts"]:
        group("Published files", [("Publication", "No files were published.")])
    return rows


def shown(value):
    if value is None or value == "":
        return "Not recorded"
    if type(value) is bool:
        return "Yes" if value else "No"
    if type(value) is int:
        return format(value, ",d")
    printable = "".join(x if x.isprintable() else "\\u%04x" % ord(x) for x in str(value))
    return " ".join(printable.split())


def pdf_rows(pdf, target, audit, common):
    """Group visible Qt text by baseline and column, keeping wraps inside their field."""
    pages = PdfReader(pdf, strict=True).pages
    renderer = pdfium.PdfDocument(pdf)
    check(len(pages) == len(renderer) > 0, "Unrenderable or empty summary")
    rows, notes, info = [], [], []
    for number, page in enumerate(pages, 1):
        lines = defaultdict(list)
        def visit(t, cm, tm, font, fs):
            # The offscreen Qt font engine can map a visible space to a tab in
            # ToUnicode. Preserve the number and position of these separators.
            t = t.replace("\t", " ")
            if t.strip("\n\r"):
                lines[round(tm[5])].append((tm[4], fs, t.strip("\n\r")))
        page.extract_text(visitor_text=visit)
        def joined(spans):
            return "".join(t for x, fs, t in sorted(spans, key=lambda row: row[0]))
        audit.eq(f"page {number} title", "Forensic Examination Summary", joined(lines.pop(146, [])))
        audit.eq(f"page {number} header", "ForensicScopeDIGITAL FORENSICS", joined(lines.pop(65, [])))
        footer = joined(lines.pop(1629, []))
        audit.eq(f"page {number} footer", "Run  "+common["run"]["run_id"]+f"Page {number}", footer)
        section = ""
        check(lines, "Missing page body")
        for y, spans in sorted(lines.items()):
            check(165 <= y <= 1588, f"Text outside body on page {number} at {y}")
            if max(fs for x, fs, t in spans) == 24:
                section = joined(spans)
                continue
            if section == "Interpretation":
                notes.append(joined(spans))
                continue
            left = joined(v for v in spans if v[0] < 385)
            right = joined(v for v in spans if v[0] >= 385)
            if left and left != "Continued":
                rows.append([section, left, right])
            else:
                check(rows and rows[-1][0] == section, f"Orphan continuation on page {number}")
                rows[-1][2] += right
        raster = renderer[number-1]
        bitmap = raster.render(scale=1.45)
        img = bitmap.to_pil()
        bbox = img.convert("L").point(lambda v: 255 if v < 180 else 0).getbbox()
        check(bbox and bbox[0] > 31 and bbox[1] > 20 and bbox[2] < img.width-25
              and bbox[3] < img.height-20, f"Missing content or margin on page {number}")
        dest = target/f"page_{number:02}.png"
        img.save(dest)
        info.append(dict(page=number, preview=dest.name, size=img.size, ink=bbox, footer=footer))
        img.close()
        bitmap.close()
        raster.close()
    renderer.close()
    for row in rows:
        row[2] = " ".join(row[2].split())
    check(rows and notes, "Missing fields or interpretation")
    audit.eq("interpretation: scope", True, "These observations do not establish" in " ".join(notes))
    if "fragments" in common["parameters"]:
        audit.eq("interpretation: ambiguity", True, "Other joins may also be valid." in " ".join(notes))
    if "entry" in common["parameters"]:
        audit.eq("interpretation: overwrite risk", True, "overwritten." in " ".join(notes))
    return rows, info, notes


def compare_rows(a, expected, actual):
    a.eq("PDF rows", len(expected), len(actual))
    for n in range(max(len(expected), len(actual))):
        row = expected[n] if n < len(expected) else MISSING
        label = " / ".join(row[:2]) if row != MISSING else "extra row"
        a.eq(f"PDF {n+1} {label}", row, actual[n] if n < len(actual) else MISSING)


def controls(case, expected, actual):
    checks = []
    def index(label):
        return next(i for i, row in enumerate(expected) if row[1] == label)
    def detect(mode, rows, affected):
        defect = Audit(mode)
        compare_rows(defect, expected, rows)
        identified = [int(d["field"].split()[1])-1 for d in defect.differences if d["field"] != "PDF rows"]
        check(identified == sorted(affected), f"Control failed: {mode}")
        checks.append(dict(control=mode, source=case, detected=defect.differences))
    if case == "E04":
        rows = deepcopy(actual)
        i = index("File SHA-256")
        rows[i][2] = ("1" if rows[i][2][0] == "0" else "0")+rows[i][2][1:]
        detect("changed_digest", rows, [i])
        rows = deepcopy(actual)
        x, y = index("Source 1"), index("Source 2")
        rows[x][2], rows[y][2] = rows[y][2], rows[x][2]
        detect("reversed_extents", rows, [x, y])
    elif case == "E05_crc":
        rows = deepcopy(actual)
        i = index("Files published")
        rows[i][2] = "1"
        detect("spurious_output", rows, [i])
    return checks


def verify_bytes(root, item, audit, c):
    v = item["verification"]
    name = item["case"]
    audit.eq("record unchanged", True, v["original_run_unchanged"])
    audit.eq("export reopens", 0, v["export_reopens"])
    audit.eq("baseline", v["baseline"], c["image"]["baseline_sha256"])
    audit.eq("deliberate change", name == "E06", v["deliberate_change"])
    audit.eq("baseline changed", name == "E06", v["baseline"] != v["before_scan"])
    for key in ("after_scan", "after_export"):
        audit.eq(key, v["before_scan"], v[key])
    if c["image"]["verification"] in ("Match", "Mismatch"):
        audit.eq("current", v["before_scan"], c["image"]["sha256"])
    audit.eq("file checks", len(c["artifacts"]), len(v["file_checks"]))
    base = safe(root, item["analysis"]).parent
    for x, trace in zip(c["artifacts"], v["file_checks"]):
        label = "file %s " % x["artifact_id"]
        for key in ("source_ranges", "name", "sha256", "size"):
            audit.eq(label+key, x[key], trace[key])
        audit.eq(label+"source read", True, trace["same_bytes"])
        data = safe(base, x["name"]).read_bytes()
        audit.eq(label+"length", x["size"], len(data))
        audit.eq(label+"digest", x["sha256"], sha256(data).hexdigest())
        if name in ("E01", "E03", "E04") or trace.get("reference_sha256"):
            audit.eq(label+"reference", x["sha256"], trace["reference_sha256"])


def scenario(a, name, c):
    run, f, n = c["run"], c["findings"], c["counts"]
    a.eq("acceptance", EXPECTED[name], (c["image"]["verification"], run["status"], n["output_count"]))
    a.eq("application comparison", "Not performed", run["original_comparison"])
    if name == "E01":
        a.eq("recovered PDF", (49696, [[2097664, 2147360]],
             "25dcf3fd421a6cfb18b3886b3703c861c5a9ed5c7bf0c4fa084d0460e91bf8c1"),
             (n["output_bytes"], c["artifacts"][0]["source_ranges"], c["artifacts"][0]["sha256"]))
    elif name == "E02":
        fat = f["fat_checks"][-1]
        a.eq("FAT2 conflict", (2, 50, 1581256), (fat["fat"], fat["first_nonzero"]["cluster"],
                                               fat["first_nonzero"]["offset"]))
    elif name == "E03":
        a.eq("cross-buffer hits", (3, 3, 60356), (n["hit_count"], n["passed_count"], n["output_bytes"]))
    elif name == "E04":
        file = c["artifacts"][0]
        a.eq("physical order", [[4608, 5632], [2048, 3072]], file["source_ranges"])
        a.eq("G03", (1, 11, 12, 11, 2048), (n["continuous_checks"], n["trial_count"], n["png_checks"],
                                             file["accepted_trial"], file["size"]))
        a.eq("PNG digest", "69e0af9f68f6ff5a61d03bd315ee30d51879938a863f8fda02ac280910ceaf44", file["sha256"])
    elif name == "E05_empty":
        a.eq("empty scan", 0, n["hit_count"])
    elif name.startswith("E05_"):
        a.eq("G04", (1, 1, 42, 43, {"CRC": 39, "IDAT": 3}),
             (n["hit_count"], n["continuous_checks"], n["trial_count"], n["png_checks"], f["rejected_by_stage"]))
        s = f["selected_trial"]
        a.eq("selected trial", {"E05_crc": 11, "E05_first": 1}.get(name), s and s["trial"])
        if name == "E05_crc":
            d, t = s["details"], f["contiguous_check"]
            a.eq("IDAT CRC", ("IDAT", [2032, 2036], [[3056, 3060]], "3BDD3AE2", "7A98B0BB"),
                 (d["chunk"], d["logical_crc_range"], d["crc_source_ranges"], d["stored_crc"], d["computed_crc"]))
            a.eq("continuous CRC", (6640, "91C5C099", "DB06FC25"),
                 (t["error_offset"], t["details"]["stored_crc"], t["details"]["computed_crc"]))
    elif name == "E06":
        a.eq("early stop", "Image verification", run["failure_stage"])
        a.eq("reason present", True, bool(run["reason"]))
    elif name.startswith("E07_"):
        a.eq("memory only", name in ("E07_setup", "E07_manifest"), c["export"]["record_source"] == "Memory only")
    elif name.startswith("E08_"):
        a.eq("case source", {"E08_bound": "Bound to run", "E08_manual": "Provided at export"}.get(
            name, "Not recorded"), c["case"]["source"])
    elif name == "E09_trials":
        a.eq("attempts", 16384, n["trial_count"])
    elif name == "E09_files":
        a.eq("file order", list(range(1, 129)), [q["artifact_id"] for q in c["artifacts"]])
        a.eq("nonconsecutive candidates", True, max(q["candidate_id"] for q in c["artifacts"]) > 128)
    elif name == "E09_text":
        a.eq("long filename", True, len(c["image"]["name"]) > 100)
        a.eq("long reason", True, len(run["reason"]) > 2000 and run["reason"].endswith("END-OF-MESSAGE"))


def faults(root, review):
    target = review/"E10"
    target.mkdir()
    a = Audit("E10")
    tests = read(safe(root, "E10/faults.json"))
    cancellations = {"in_progress", "late_cancel", "expired", "close"}
    required = {"source", "child", "run", "other_run", "export", "pending", "alias", "write", "readback",
                "conflict", "replaced"} | cancellations
    skipped = [t["mode"] for t in tests if t["status"] == "Not tested"]
    if skipped:
        check(skipped == ["alias"], "Unexpected missing exercise")
        required.add("alias_simulated")
    a.eq("modes", sorted(required), sorted(t["mode"] for t in tests))
    for t in tests:
        k = t["mode"]
        if k in skipped:
            continue
        a.eq(k+".status", "Export cancelled" if k in cancellations else "Export failed", t["status"])
        for label, value in (("published", False), ("original_unchanged", True), ("old_export_unchanged", True)):
            a.eq(k+"."+label, value, t[label])
    for filename in ("report.json", "summary.pdf"):
        a.eq(filename, 2, len(list(safe(root, "E10").rglob(filename))))
    write(target/"comparison.json", dict(source="E10/faults.json", skipped=skipped, checks=a.values,
                                         differences=a.differences))
    check(not a.differences, "Unexpected fault result")
    return {"checked": len(tests)-len(skipped), "not_tested": skipped, "differences": len(a.differences)}


def verify(root, review, item, negatives):
    name = item["case"]
    folder = review/name
    folder.mkdir()
    a = Audit(name)
    export = safe(root, item["export"])
    raw = safe(root, item["analysis"])
    check({p.name for p in export.iterdir()} == {"report.json", "summary.pdf"}, "Unpaired publication")
    check(export.name == "export_"+item["input"]["export_id"], "Wrong export directory")
    a.eq("capture", fingerprint(item), fingerprint(read(safe(export.parent, name+"_capture.json"))))
    a.eq("expected status", EXPECTED[name][1], item["expected"])
    if name in ("E01", "E02", "E03", "E04", "E05_crc", "E05_empty", "E06"):
        a.eq("real desktop", "desktop", item["kind"])
        for suffix in ("analysis", "export"):
            check(safe(export.parent, f"{name}_{suffix}.png").stat().st_size > 0, "Missing screenshot")
    report = read(safe(export, "report.json"))
    record = read(raw)
    if item["saved_run"]:
        a.eq("run directory", "run_"+record["run_id"], raw.parent.name)
        a.eq("saved analysis", "run.json", raw.name)
        a.eq("analysis inventory", sorted(["run.json"]+[x["name"] for x in record["outputs"]]),
             sorted(x.name for x in raw.parent.iterdir()))
    else:
        a.eq("captured finalize", name+"_memory.json", raw.name)
    a.eq("fields", ["common", "record", "schema_version"], sorted(report))
    a.eq("schema", "forensicscope.run-report/1", report["schema_version"])
    # Compare the entire typed tree. Record only the two canonical digests on success.
    a.eq("record SHA-256 (canonical)", fingerprint(record), fingerprint(report["record"]))
    if fingerprint(record) != fingerprint(report["record"]):
        a.compare("record", record, report["record"])
    common = independent_values(record, item)
    a.compare("common", common, report["common"])
    scenario(a, name, common)
    verify_bytes(root, item, a, common)
    expected = visible_expected(common)
    rows, pages, notes = pdf_rows(safe(export, "summary.pdf"), folder, a, common)
    compare_rows(a, expected, rows)
    if not a.differences:
        negatives.extend(controls(name, expected, rows))
    result = dict(case=name, kind=item["kind"], run_id=record["run_id"], export_id=item["input"]["export_id"],
                  analysis=item["analysis"], export=item["export"], pages=len(pages), rows=len(rows),
                  published=len(record["outputs"]), checks=len(a.values), differences=len(a.differences))
    write(folder/"comparison.json", {**result, "differences": a.differences, "values": a.values,
                                     "rendering": pages, "interpretation": notes})
    print(name, result["pages"], "pages,", len(rows), "rows,", len(a.differences), "differences",
          str(a.differences[:1])[:300] if a.differences else "", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--review-name", default="review")
    args = parser.parse_args()
    check(re.fullmatch(r"review[A-Za-z0-9_-]*", args.review_name), "Use a new review folder name")
    root = args.evidence_dir.resolve(strict=True)
    items = read(safe(root, "cases.json"))
    check(sorted(i["case"] for i in items) == sorted(EXPECTED), "Missing, duplicate or extra cases")
    for filename in ("summary.pdf", "report.json"):
        check({p for p in root.rglob(filename)} == {safe(root, i["export"]+"/"+filename) for i in items},
              f"Missing or unexpected exports: {filename}")
    review = root/args.review_name
    review.mkdir()
    negatives = []
    results = [verify(root, review, i, negatives) for i in items]
    fault_result = faults(root, review)
    check(len({r["export_id"] for r in results}) == len(items), "Export identity reused")
    groups = defaultdict(list)
    for result in results:
        groups[result["run_id"]].append(result["case"])
    repeats = sorted(sorted(v) for v in groups.values() if len(v) > 1)
    check(repeats == [["E05_crc", "E05_first", "E05_none"],
                      ["E08_author", "E08_bound", "E08_empty", "E08_manual"],
                      ["E10_control", "E10_retry"]], "Unexpected analysis reuse")
    summary = dict(python=sys.version, packages={k: importlib.metadata.version(k)
                   for k in ("pypdf", "pypdfium2", "Pillow")}, cases=results, faults=fault_result,
                   reports=len(results), distinct_runs=len(groups), negative_controls=negatives,
                   **{k: sum(r[k] for r in results) for k in ("checks", "differences", "rows", "pages")})
    write(review/"summary.json", summary)
    print({k: v for k, v in summary.items() if k not in ("cases", "negative_controls")})
    check(summary["differences"] == 0 and len(negatives) == 3, "Field differences or missing controls")
    print("Verified all pairs. Negative controls detected:", ", ".join(x["control"] for x in negatives))


if __name__ == "__main__":
    main()
