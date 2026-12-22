"""Capture two real offscreen windows and independent checks via the desktop entry point."""

import hashlib
import json
import os
import runpy
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform == "win32" else "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QSplitter

from .test_recovery_window import ARCHIVE, occupied, sha, wait_until


PROJECT = Path(__file__).resolve().parents[1]


def capture(window, source, results, case):
    def finish(state):
        wait_until(lambda: window._worker is None)
        QApplication.processEvents()
        assert window.status_label.text() == state, window.detail_label.text()

    before = sha(source)
    view = window.directory_view
    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
        window.open_button.click()
    finish("Baseline recorded")
    window.verify_button.click()
    finish("Match")
    window.tabs.setCurrentWidget(view)
    view.read_button.click()
    finish("Match")
    view.table.selectRow(1)
    assert view.selected_entry().name == "?SB_TEST.PDF" and view.recover_button.isEnabled()
    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(results)):
        view.recover_button.click()
    finish("Match")
    report = view.recovery
    run = results / ("run_" + report["run_id"])
    assert json.loads((run/"run.json").read_text(encoding="utf-8")) == report
    after = sha(source)
    assert before == after == report["image"]["sha256"] == report["image"]["baseline_sha256"]
    assert report["original_comparison"] == "Not performed"
    check = {"case": case, "source": source.name, "image_bytes": source.stat().st_size,
             "image_before": before, "image_after": after, "source_unchanged": before == after,
             "run_id": report["run_id"], "result": report["status"],
             "output_count": report["output_count"], "source_range": report["planned_range"],
             "free_entries": [c["free"] for c in report["fat_checks"]]}
    assert report["planned_range"] == [2097664, 2147360]
    if case == "R01":
        assert report["status"] == "Extracted" and report["output_count"] == 1
        assert check["free_entries"] == [98, 98]
        output = report["outputs"][0]
        payload = (run/output["name"]).read_bytes()
        # Only after the application has published the candidate.
        with ZipFile(ARCHIVE) as z:
            reference = z.read("original/USB_Test.pdf")
        check.update(output_bytes=len(payload), same_bytes=payload == reference,
                     reference_bytes=len(reference), reference_sha256=hashlib.sha256(reference).hexdigest(),
                     output_sha256=hashlib.sha256(payload).hexdigest())
        assert check["same_bytes"] and len(payload) == 49696
        assert check["reference_sha256"] == check["output_sha256"] == output["sha256"]
        filename = "ForensicScope_R01_Recovery.png"
    else:
        assert report["status"] == "Rejected" and report["output_count"] == 0
        assert [p.name for p in run.iterdir()] == ["run.json"]
        assert check["free_entries"] == [98, 97]
        check["offending_entry"] = report["fat_checks"][1]["first_nonzero"]
        assert check["offending_entry"] == {"cluster": 50, "offset": 1581256,
                                            "raw": "FF FF FF 0F", "value": 268435455}
        filename = "ForensicScope_R04_Cluster_Not_Free.png"
    QApplication.processEvents()
    view.findChild(QSplitter).setSizes([104, 246])
    QApplication.processEvents()
    assert window.grab().save(str(results/filename))
    (results/"comparison.json").write_text(json.dumps(check, indent=2)+"\n", encoding="utf-8")
    print(case, check["result"], run.name)


def drive():
    window = next(w for w in QApplication.topLevelWidgets() if w.windowTitle() == "ForensicScope")
    if not QFontDatabase.families():
        raise RuntimeError("No fonts in the selected Qt platform. Use the native platform.")
    window.resize(1190, 834)
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
        "SHA-256 comparison", "Partition Information", "Volume Information",
        "Root Directory", "File Carving"]
    evidence = PROJECT.parent / ("ForensicScope_Step04_Evidence_" + uuid4().hex)
    evidence.mkdir()
    print(evidence.name)
    try:
        with tempfile.TemporaryDirectory(dir=PROJECT/"tests", prefix="F4_") as tmp:
            for case in ("R01", "R04"):
                results = evidence/case
                results.mkdir()
                if case == "R01":
                    source = Path(tmp)/"02_working_image.dd"
                    with ZipFile(ARCHIVE) as z, z.open(source.name) as f, source.open("xb") as target:
                        shutil.copyfileobj(f, target)
                else:
                    source = Path(tmp)/"occupied_cluster_50.img"
                    occupied(source)
                capture(window, source, results, case)
    finally:
        window.close()
        wait_until(lambda: not window.isVisible() and window._worker is None)
    return 0


if __name__ == "__main__":
    if not ARCHIVE.is_file():
        raise SystemExit("The Assignment 1 course archive is required for R01.")
    if not __debug__:
        raise SystemExit("Run without -O so the independent assertions are active.")
    sys.path.insert(0, str(PROJECT/"src"))
    # Run the unmodified desktop script. Use the test driver for the outer event loop.
    show = QMainWindow.show

    def hidden_show(window):
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        show(window)

    with patch.object(QApplication, "exec", staticmethod(drive)), \
            patch.object(QMainWindow, "show", hidden_show):
        runpy.run_path(str(PROJECT/"src"/"main.py"), run_name="__main__")
