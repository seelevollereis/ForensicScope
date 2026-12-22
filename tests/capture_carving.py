"""Exercise the unmodified desktop entry, including private T3 reference checks."""

from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform == "win32" else "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow

from .carving_samples import A1, A3, RANGES, member, mixed, original
from .test_recovery_window import sha, wait_until


PROJECT = Path(__file__).resolve().parents[1]


def inputs():
    yield "C01", member(A3, "contiguous.dd"), {"PNG": (2048, 4096)}
    yield "C02", bytes(37)+original("JPEG")+bytes(16), {"JPEG": (37, 8649)}
    j = original("JPEG")
    yield "C02_COM", j[:20]+bytes.fromhex("FF FE 00 06 41 FF D9 42")+j[20:], {"JPEG": (0, 8620)}
    yield "C03", member(A1, "02_working_image.dd"), {"PDF": (2097664, 2147360)}
    for fmt, n in (("PNG", 12), ("JPEG", 2), ("PDF", 6)):
        yield "C04_"+fmt, original(fmt)[:-n], {}
    broken = bytearray(original("PNG"))
    broken[110] ^= 1
    yield "C05", broken, {}
    yield "C06", original("PDF").replace(b"startxref\n49160", b"startxref\n49161"), {}
    yield "C07", mixed(), dict(zip(("PNG", "JPEG", "PDF"), RANGES))
    yield "C08", bytes(4096), {}
    yield "C09", member(A3, "contiguous.dd"), {}
    for stem in ("ordered", "reversed", "damaged"):
        yield "C10_"+stem, member(A3, stem+".dd"), {}


def check(case, r, dest, data, expected):
    assert r["original_comparison"] == "Not performed"
    assert r["output_count"] == len(expected)
    assert r["image"]["bytes_read"] == r["bytes_searched"] == len(data)
    assert r["status"] == ("Failed" if case == "C09" else "Completed")
    results = []
    rows = {row["id"]: row for row in r["candidates"]}
    assert {f["name"] for f in r["outputs"]} == {p.name for p in dest.iterdir()} - {"run.json"}
    for f in r["outputs"]:
        row = rows[f["candidate_id"]]
        fmt = row["format"]
        ref = original(fmt)
        if case == "C02_COM":
            ref = ref[:20]+bytes.fromhex("FF FE 00 06 41 FF D9 42")+ref[20:]
        a, b = expected[fmt]
        assert f["source_ranges"] == [[a, b]] and (row["start"], row["end"]) == (a, b)
        payload = (dest/f["name"]).read_bytes()
        assert payload == ref == data[a:b] and f["size"] == len(ref)
        assert sha256(payload).hexdigest() == sha256(ref).hexdigest() == f["sha256"]
        results.append({"format": fmt, "range": [a, b], "length": len(ref), "identical": True,
                        "reference_sha256": sha256(ref).hexdigest(), "output_sha256": f["sha256"]})
    assert {x["format"] for x in results} == set(expected)
    if case.startswith("C04"):
        assert r["by_status"] == {"Truncated": 1}
    if case in ("C05", "C06"):
        assert r["by_status"] == {"Invalid": 1}
        assert rows[1]["stage"] == ("CRC" if case == "C05" else "startxref")
    if case == "C07":
        assert r["hit_count"] == r["passed_count"] == 3
        assert sum(f["size"] for f in r["outputs"]) == 60356
    if case.startswith("C10"):
        h, t = (2048, 5632) if case.endswith("ordered") else (4608, 3072)
        assert r["png_hints"]["headers"] == [h] and r["png_hints"]["ends"] == [t]
        assert r["hit_count"] == 1 and r["passed_count"] == 0
    return results


def capture(w, case, source, expected, results):
    def finish(state):
        wait_until(lambda: w._worker is None)
        QApplication.processEvents()
        assert w.status_label.text() == state, w.detail_label.text()

    results.mkdir()
    view = w.carving_view
    before = sha(source)
    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
        w.open_button.click()
    finish("Baseline recorded")
    assert not view.scan_button.isEnabled()
    w.verify_button.click()
    finish("Match")
    w.tabs.setCurrentWidget(view)
    if case == "C01":
        assert not w.directory_view.recover_button.isEnabled()
        assert not w.directory_view.read_button.isEnabled()
    for fmt, box in view.checks.items():
        box.setChecked(case != "C03" or fmt == "PDF")
    assert view.scan_button.isEnabled()
    if case == "C09":
        # Deliberate change to a test copy, outside the target PNG.
        with source.open("r+b") as f:
            first = f.read(1)[0]
            f.seek(0)
            f.write(bytes([first ^ 1]))
    data = source.read_bytes()
    scan_digest = sha256(data).hexdigest()
    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(results)):
        view.scan_button.click()
    finish("Mismatch" if case == "C09" else "Match")
    report = view.report
    dest = results/("run_"+report["run_id"])
    assert json.loads((dest/"run.json").read_text(encoding="utf-8")) == report
    assert before == report["image"]["baseline_sha256"]
    after = sha(source)
    assert scan_digest == after == report["image"]["sha256"]
    assert (before != after) == (case == "C09")
    checks = check(case, report, dest, data, expected)
    summary = {"case": case, "bytes": len(data), "run_id": report["run_id"], "baseline": before,
               "before_scan": scan_digest, "after_scan": after, "unchanged_by_scan": scan_digest == after,
               "control_change_before_scan": case == "C09", "independent_checks": checks,
               "observed": report["by_status"], "output_count": report["output_count"],
               "run_status": report["status"], "assertions": "Passed"}
    (results/"comparison.json").write_text(json.dumps(summary, indent=2)+"\n", encoding="utf-8")
    if case in ("C01", "C03", "C04_JPEG", "C07", "C09"):
        if case == "C07":
            view.table.selectRow(2)
        QApplication.processEvents()
        assert w.grab().save(str(results/f"ForensicScope_{case}.png"))
    print(case, report["status"], report["by_status"], "saved", len(checks), flush=True)
    return summary


def drive():
    w = next(w for w in QApplication.topLevelWidgets() if w.windowTitle() == "ForensicScope")
    assert QFontDatabase.families(), "Use the Windows Qt platform for readable text."
    assert [w.tabs.tabText(i) for i in range(w.tabs.count())] == [
        "SHA-256 comparison", "Partition Information", "Volume Information", "Root Directory", "File Carving"]
    w.resize(1000, 680)
    QApplication.processEvents()
    assert w.width() <= 1000 and w.height() <= 680
    w.resize(1220, 858)
    QApplication.processEvents()
    w.carving_view.split.setSizes([711, 428])
    results = PROJECT.parent / ("ForensicScope_Step05_Evidence_" + uuid4().hex)
    results.mkdir()
    print(results.name, flush=True)
    summaries = []
    try:
        with tempfile.TemporaryDirectory(dir=PROJECT/"tests", prefix="F5_") as tmp:
            for case, data, expected in inputs():
                source = Path(tmp)/(case+".dd")
                source.write_bytes(data)
                summaries.append(capture(w, case, source, expected, results/case))
        (results/"cases.json").write_text(json.dumps(summaries, indent=2)+"\n", encoding="utf-8")
    finally:
        w.close()
        wait_until(lambda: not w.isVisible() and w._worker is None)
    return 0


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable independent assertions with -O.")
    sys.path.insert(0, str(PROJECT/"src"))
    show = QMainWindow.show

    def hidden_show(window):
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        show(window)

    with patch.object(QApplication, "exec", staticmethod(drive)), \
            patch.object(QMainWindow, "show", hidden_show):
        runpy.run_path(str(PROJECT/"src"/"main.py"), run_name="__main__")
