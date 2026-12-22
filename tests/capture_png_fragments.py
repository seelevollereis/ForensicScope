"""Run T4 from the regular desktop entry and check each publication independently."""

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

from .carving_samples import A3, member, original
from .test_recovery_window import sha, wait_until


PROJECT = Path(__file__).resolve().parents[1]
EXPECTED = "69e0af9f68f6ff5a61d03bd315ee30d51879938a863f8fda02ac280910ceaf44"
CASES = (
    ("G01", "contiguous", 0, [[2048, 4096]]),
    ("G02", "ordered", 8, [[2048, 3072], [4608, 5632]]),
    ("G03", "reversed", 11, [[4608, 5632], [2048, 3072]]),
    ("G04", "damaged", 42, []),
)


def check_damage(row, counts, data):
    assert row["fragment_status"] == "Exhausted" and row["accepted_trial"] is None
    assert counts["rejected_by_stage"] == {"CRC": 39, "IDAT": 3}
    assert sum(t["stage"] == "IDAT" and t["status"] == "Truncated" for t in row["trials"]) == 3
    t = row["trials"][10]
    assert (t["trial"], t["h"], t["x"], t["y"], t["t"]) == (11, 4608, 5632, 2048, 3072)
    assert (t["stage"], t["logical_error_offset"], t["physical_error_offset"]) == ("CRC", 2032, 3056)
    d = t["details"]
    assert (d["chunk"], d["logical_chunk_offset"], d["physical_chunk_offset"]) == ("IDAT", 102, 4710)
    assert d["logical_crc_range"] == [2032, 2036] and d["crc_source_ranges"] == [[3056, 3060]]
    assert (d["stored_crc"], d["computed_crc"]) == ("3BDD3AE2", "7A98B0BB")
    c = row["contiguous_check"]
    assert c["stage"] == "CRC" and c["error_offset"] == 6640
    assert (c["details"]["stored_crc"], c["details"]["computed_crc"]) == ("91C5C099", "DB06FC25")
    ref = member(A3, "reversed.dd")
    diff = [(i, a, b, a ^ b) for i, (a, b) in enumerate(zip(ref, data, strict=True)) if a != b]
    assert diff == [(2098, 0x78, 0x79, 1)]
    logical = 5632 - 4608 + diff[0][0] - 2048
    assert logical == 1074
    return {"continuous_check": c, "join_11": t, "independent_image_comparison": {
        "reference": "reversed.dd", "reference_sha256": sha256(ref).hexdigest(),
        "image_offset": diff[0][0], "before_hex": "78", "after_hex": "79", "xor": 1,
        "logical_offset_for_join_11": logical, "source": "test-side byte comparison, not CRC localization"}}


def capture(w, case, name, count, ranges, source, results):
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
    assert not w.directory_view.read_button.isEnabled()
    assert not w.directory_view.recover_button.isEnabled()
    assert all(b.isChecked() for b in view.checks.values())
    view.fragments.setChecked(True)
    assert view.scan_button.isEnabled()
    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(results)):
        view.scan_button.click()
    finish("Match")
    report = view.report
    dest = results/("run_"+report["run_id"])
    assert json.loads((dest/"run.json").read_text(encoding="utf-8")) == report
    data = source.read_bytes()
    after = sha(source)
    assert before == after == report["image"]["baseline_sha256"] == report["image"]["sha256"]
    assert report["image"]["bytes_read"] == report["bytes_searched"] == len(data) == 8192
    assert data[510:512] != b"\x55\xaa"
    assert report["image"]["verification"] == "Match" and report["status"] == "Completed"
    assert report["original_comparison"] == "Not performed"
    assert report["hit_count"] == 1
    assert report["passed_count"] == report["output_count"] == len(report["outputs"]) == int(bool(ranges))
    assert {x["name"] for x in report["outputs"]} == {p.name for p in dest.iterdir()} - {"run.json"}
    row, = report["candidates"]
    f = report["fragments"]
    assert f["continuous_checks"] == 1 and f["png_checks"] == count+1
    assert f["pair_count"] == int(count > 0)
    assert len(row["trials"]) == row["trial_count"] == f["trial_count"] == count
    summary = {"case": case, "input": name+".dd", "bytes": len(data), "run_id": report["run_id"],
               "verification": "Match", "before": before, "after": after, "mbr_trailer": data[510:512].hex(),
               "source_ranges": ranges, "counts": f, "output_count": report["output_count"],
               "accepted_trial": row["accepted_trial"], "status": row["status"]}
    if ranges:
        output, = report["outputs"]
        assert output["source_ranges"] == ranges
        restored = (dest/output["name"]).read_bytes()
        recovered = b"".join(data[a:b] for a, b in output["source_ranges"])
        ref = original("PNG")
        assert recovered == ref == restored
        assert output["size"] == row["length"] == len(ref) == 2048
        assert sha256(restored).hexdigest() == output["sha256"] == EXPECTED
        assert row["accepted_trial"] == (count or None)
        assert view.model.index(0, 5).data() == "Saved"
        if count:
            assert view.trial.value() == count and row["status"] == "Reassembled"
            assert "Other joins may also be valid." in view.details.toPlainText()
        summary.update(three_way_identical=True, reference_sha256=sha256(ref).hexdigest(),
                       extracted_sha256=sha256(recovered).hexdigest(), file_sha256=output["sha256"])
    else:
        summary.update(check_damage(row, f, data))
        view.trial.setValue(11)
        assert view.model.index(0, 5).data() == "Not saved"
        assert all(s in view.details.toPlainText() for s in ("3BDD3AE2", "7A98B0BB", "[3056, 3060)"))
    if case in ("G03", "G04"):
        assert all(s in view.details.toPlainText() for s in ("[4608, 5632)", "[2048, 3072)", "Join 11 "))
    QApplication.processEvents()
    assert w.grab().save(str(results/f"ForensicScope_{case}.png"))
    summary["assertions"] = "Passed"
    (results/"comparison.json").write_text(json.dumps(summary, indent=2)+"\n", encoding="utf-8")
    print(case, row["status"], "joins", count, "saved", report["output_count"], "PASS", flush=True)
    return summary


def drive():
    w = next(w for w in QApplication.topLevelWidgets() if w.windowTitle() == "ForensicScope")
    assert QFontDatabase.families()
    if sys.platform == "win32":
        assert QApplication.platformName() == "windows"
    view = w.carving_view
    assert w.tabs.indexOf(view) == 4 and not view.fragments.isChecked()
    w.resize(1000, 680)
    w.tabs.setCurrentWidget(view)
    QApplication.processEvents()
    assert w.width() <= 1000 and w.height() <= 680, (w.width(), w.height())
    assert all(widget.isVisibleTo(view) and view.rect().contains(widget.geometry())
               for widget in (view.scan_button, view.fragments, view.geometry_label, view.limit))
    w.resize(1220, 858)
    QApplication.processEvents()
    view.split.setSizes([669, 470])
    results = PROJECT.parent / ("ForensicScope_Step06_Evidence_" + uuid4().hex)
    results.mkdir()
    print(results.name, flush=True)
    summaries = []
    try:
        with tempfile.TemporaryDirectory(dir=PROJECT/"tests", prefix="F6_") as tmp:
            for case, name, count, spans in CASES:
                source = Path(tmp)/(case+".dd")
                source.write_bytes(member(A3, name+".dd"))
                summaries.append(capture(w, case, name, count, spans, source, results/case))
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
