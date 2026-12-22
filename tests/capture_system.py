"""T1-T6. Exercise the production Qt entry point twice with one case, then go offline."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.environ["QT_QPA_PLATFORM"] == "offscreen":
    os.environ.setdefault("QT_QPA_FONTDIR", str(Path(os.environ["SystemRoot"])/"Fonts"))
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QMessageBox

from tests import capture_case_history as desktop
from tests.capture_case_history import Desktop, now, observe, inventory, shot, save, wait_until
from tests.carving_samples import A1, A3, original, member, mixed
from tests.test_partition_window import make_image
from tests.test_recovery_window import occupied

PROJECT = Path(__file__).resolve().parents[1]
T4 = ("contiguous", "ordered", "reversed", "damaged")
FORMATS = ("PNG", "JPEG", "PDF")
SOURCE = "02_working_image.dd"


def prepare(temp):
    with ZipFile(A1) as archive, archive.open(SOURCE) as src, (temp/SOURCE).open("xb") as out:
        shutil.copyfileobj(src, out)
    (temp/"mixed.dd").write_bytes(mixed())
    for fmt, cut in zip(FORMATS, (12, 2, 6)):
        (temp/f"short_{fmt}.dd").write_bytes(original(fmt)[:-cut])
    for name in T4:
        (temp/(name+".dd")).write_bytes(member(A3, name+".dd"))
    (temp/"overrun.dd").write_bytes(make_image((1, 0x0C, 1, 8)))
    occupied(temp/"occupied.dd")
    shutil.copyfile(temp/SOURCE, temp/"changed.dd")


def entry_screen(w, folder, tab, name):
    w.tabs.setCurrentIndex(tab)
    shot(w, folder/(name+".png"))


def negative_recovery(ui, path, cancel):
    w = ui.w
    v = w.directory_view
    w.tabs.setCurrentWidget(v)
    v.read_button.click()
    ui.wait()
    v.table.selectRow(1)
    assert v.recover_button.isEnabled()
    baseline = observe(path)
    if not cancel:
        # Only the independently created negative-control copy is changed.
        assert path.name == "changed.dd"
        with path.open("r+b") as f:
            f.seek(-1, os.SEEK_END)
            last = f.read(1)[0]
            f.seek(-1, os.SEEK_END)
            f.write(bytes([last ^ 1]))
    before = observe(path)
    click = now()
    if cancel:
        paused, release = Event(), Event()
        cls = sys.modules["worker"].RecoveryWorker
        consume = cls._consume

        def wait_during_read(worker, offset, block):
            consume(worker, offset, block)
            if not offset:
                paused.set()
                if not release.wait(15):
                    raise RuntimeError("Cancellation test timed out")

        with patch.object(cls, "_consume", wait_during_read):
            v.recover_button.click()
            try:
                wait_until(paused.is_set)
                assert w.cancel_button.isEnabled()
                w.cancel_button.click()
            finally:
                release.set()
            ui.wait()
    else:
        v.recover_button.click()
        ui.wait()
    done = now()
    a = w._latest_run
    assert a and a.folder and "History saved" in ui.s.message.text()
    r = a.record
    expected = ("Cancelled", "Not verified") if cancel else ("Failed", "Mismatch")
    assert (r["status"], r["image"]["verification"]) == expected, r
    assert r["outputs"] == [] and r["reason"]
    after = observe(path)
    assert before["sha256"] == after["sha256"]
    return a, dict(run_id=r["run_id"], image_id=ui.s.image_id, baseline=baseline,
                   before=before, click=click, complete=done, after=after,
                   folder=desktop.rel(a.folder), history=ui.s.message.text())


def analyze(ui, root, temp):
    w = ui.w
    screens = root/"screens"
    c = ui.create(root/"case", "FS-09", "Course integration, local fixtures only")
    rows = []
    layouts = {}
    first = None

    def log(name, path, analysis, obs):
        nonlocal first
        record = analysis.record
        assert record == json.loads((analysis.folder/"run.json").read_bytes())
        assert record["image"]["name"] == path.name
        assert analysis.binding["case_id"] == c.id
        if first is None:
            first = analysis.folder
        obs.update(name=name, file=path.name, binding=analysis.binding,
                   status=record["status"], count=record["output_count"],
                   verification=record["image"]["verification"],
                   first_inventory=inventory(first))
        rows.append(obs)
        shot(w, screens/(name+".png"))
        print(name, obs["status"], obs["verification"], obs["count"], flush=True)

    path = temp/SOURCE
    ui.image(path)
    layout = w.volume_view.current_layout
    assert layout and layout.source.start == 1048576 and layout.cluster_size == 512
    layouts[SOURCE] = dict(start=layout.source.start, cluster=layout.cluster_size,
                           root=list(layout.root_range), fat=layout.fat_ranges,
                           partition=w.partition_view.status.text(), volume=w.volume_view.status.text())
    for n, label in enumerate(("verification", "partition", "volume")):
        entry_screen(w, screens, n, label)
    for i in (1, 2):
        if i == 2:
            ui.verify()
        a, obs = ui.run(path, recovery=True)
        assert a.record["status"] == "Extracted"
        h = ui.history()
        assert ui.select(h, 0).record == a.record
        obs["detail"] = h.details.toPlainText()
        h.reject()
        log("recover"+str(i), path, a, obs)

    for name in ("mixed", "short_PNG", "short_JPEG", "short_PDF", *T4):
        path = temp/(name+".dd")
        ui.image(path)
        if name in T4:
            layouts[name] = dict(status=w.partition_view.status.text(),
                    can_read=w.directory_view.read_button.isEnabled(),
                    can_scan=w.carving_view.scan_button.isEnabled())
            assert layouts[name] == dict(status="No MBR signature", can_read=False, can_scan=True)
            if name == "reversed":
                entry_screen(w, screens, 1, "no_partition")
        a, obs = ui.run(path, fragments=name in T4)
        log(name, path, a, obs)

    path = temp/"overrun.dd"
    before = observe(path)
    ui.image(path)
    w.partition_view.table.selectRow(0)
    entry_screen(w, screens, 1, "overrun")
    assert w.partition_view.verified_partition is None and w.volume_view.current_layout is None
    assert w.partition_view.status.text() == "Invalid layout" and not w.directory_view.read_button.isEnabled()
    layouts["overrun"] = dict(status=w.partition_view.status.text(), verification=w._integrity,
        details=w.partition_view.details.toPlainText(), before=before, after=observe(path),
        can_read=w.directory_view.read_button.isEnabled(), image_id=ui.s.image_id,
        history_rows=len(c.page()[0]))
    path = temp/"occupied.dd"
    ui.image(path)
    a, obs = ui.run(path, recovery=True)
    assert a.record["status"] == "Rejected"
    log("occupied", path, a, obs)
    for name, path in (("changed", temp/"changed.dd"), ("cancel", temp/SOURCE)):
        ui.image(path)
        a, obs = negative_recovery(ui, path, name == "cancel")
        log(name, path, a, obs)
    assert len(rows) == len(c.page()[0]) == 13
    assert len({o["run_id"] for o in rows}) == 13
    save(root/"A.json", dict(rows=rows, layouts=layouts))


def offline(ui, root):
    # No A.json, recorded run IDs, input DD paths or expected order are passed to process B.
    c = ui.open_case(next((root/"case").glob("case_*")))
    h = ui.history()
    assert len(h.rows) == 13
    rows = []
    for i in reversed(range(len(h.rows))):
        a = ui.select(h, i)
        r = a.record
        rid = r["run_id"]
        assert not a.image_path.exists() and h.table.item(i, 0).data(Qt.UserRole) == rid
        tag = "history_%02d" % (len(rows)+1)
        trial = None
        if a.image_path.stem in ("damaged", "reversed"):
            trial = 11
            h.trial.setValue(trial)
            assert "Join 11" in h.details.toPlainText()
        rows.append(dict(run_id=rid, case_id=c.id, image_id=a.binding["image_id"],
            row=[h.table.item(i, col).text() for col in range(7)],
            detail=h.details.toPlainText(), verification=r["image"]["verification"],
            status=r["status"], offline=not a.image_path.exists()))
        if i in (0, 12) or trial:
            shot(h, root/"screens"/(tag+".png"))
        ui.export(root/"screens", tag, h, trial)
    h.reject()
    assert not ui.w.baseline and not ui.w._latest_run and not ui.w._can_scan()
    save(root/"B.json", dict(rows=rows, reports=ui.reports, history_count=len(c.page()[0]),
         first_inventory=inventory(c.root/"runs"/("run_"+rows[0]["run_id"]))))


def run_ui(mode, root, temp):
    desktop.ROOT = root
    sys.path.insert(0, str(PROJECT/"src"))

    def drive():
        app = QApplication.instance()
        w = next(v for v in app.topLevelWidgets() if v.windowTitle()=="ForensicScope")
        w.resize(1160, 770)
        QApplication.processEvents()
        print("Qt", app.platformName(), "pid", os.getpid(), flush=True)
        ui = Desktop(w)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            try:
                if mode == "A":
                    analyze(ui, root, temp)
                else:
                    offline(ui, root)
            finally:
                w.close()
                wait_until(lambda: not w.isVisible() and not w._worker and not w.cases.job)
        return 0

    def hidden(show):
        def wrapper(widget):
            widget.setAttribute(Qt.WA_DontShowOnScreen)
            show(widget)
        return wrapper

    with patch.object(QApplication, "exec", staticmethod(drive)), \
            patch.object(QMainWindow, "show", hidden(QMainWindow.show)), \
            patch.object(QDialog, "show", hidden(QDialog.show)):
        runpy.run_path(str(PROJECT/"src"/"main.py"), run_name="__main__")


def byte_checks(root, temp):
    result = {}
    for row in json.loads((root/"A.json").read_bytes())["rows"]:
        folder = root/row["folder"]
        r = json.loads((folder/"run.json").read_bytes())
        outputs = []
        for item in r["outputs"]:
            if "entry" in r:
                fmt = "PDF"
                ranges = [item["source_range"]]
            else:
                fmt = next(x["format"] for x in r["candidates"] if x["id"] == item["candidate_id"])
                ranges = item["source_ranges"]
            parts = []
            with (temp/row["file"]).open("rb") as src:
                for begin, end in ranges:
                    src.seek(begin)
                    parts.append(src.read(end-begin))
            data = (folder/item["name"]).read_bytes()
            ref = original(fmt)
            assert b"".join(parts) == data == ref
            assert sha256(ref).hexdigest() == item["sha256"]
            outputs.append(dict(format=fmt, ranges=ranges, size=len(ref),
                                sha256=sha256(ref).hexdigest(), identical=True))
        result[row["run_id"]] = outputs
    save(root/"bytes.json", result)


def parent(root):
    root.mkdir()
    (root/"screens").mkdir()
    processes = []

    def launch(mode, temp=None):
        cmd = [sys.executable, "-B", "-m", "tests.capture_system", "--evidence-dir",
               str(root), "--child", mode]
        if temp is not None:
            cmd += ["--temp", str(temp)]
        start = now()
        with (root/(mode+".out.txt")).open("xb") as out, (root/(mode+".err.txt")).open("xb") as err:
            process = subprocess.Popen(cmd, executable=sys.executable, stdout=out, stderr=err)
            code = process.wait()
        processes.append(dict(mode=mode, pid=process.pid, started=start, ended=now(), exit_code=code))
        print(mode, process.pid, code, flush=True)
        save(root/(mode+".process.json"), processes[-1])
        if code:
            raise RuntimeError((root/(mode+".err.txt")).read_text(encoding="utf8")[-1400:])

    with TemporaryDirectory(dir=PROJECT/"tests", prefix="FS09_") as scratch:
        temp = Path(scratch)/"evidence"
        temp.mkdir()
        prepare(temp)
        launch("A", temp)
        byte_checks(root, temp)
    assert not temp.exists()
    launch("B")
    save(root/"processes.json", processes)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--child", choices=("A", "B"))
    parser.add_argument("--temp", type=Path)
    args = parser.parse_args()
    if args.child:
        run_ui(args.child, args.evidence_dir.resolve(), args.temp)
    else:
        parent(args.evidence_dir.resolve())
