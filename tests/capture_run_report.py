"""T6 desktop capture with independent post-analysis evidence, no public uploads."""

import argparse
import builtins
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform == "win32" else "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMainWindow

from .carving_samples import A1, A3, member, mixed, original, png
from .test_recovery_window import occupied, sha, wait_until
from .test_png_fragments_scan import layout, payload
from .run_report_samples import full_search_image, make_carving, make_recovery, finish
from src.evidence import ReadCancelled
from src.png_fragments import FragmentOptions
from src.report_output import ExportWorker
from src.run_report import Analysis, ReportRequest

PROJECT = Path(__file__).resolve().parents[1]
EXPECTED_STATES = {
    "E01": "Extracted", "E02": "Rejected", "E06": "Failed",
    "E07_plan": "Rejected", "E07_read": "Cancelled", "E07_cancel": "Cancelled",
    "E07_limit": "Incomplete", "E07_setup": "Failed", "E07_manifest": "Failed", "E09_text": "Failed",
}


def save(path, obj):
    with path.open("x", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def stamp(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in folder.rglob("*") if p.is_file()}


@contextmanager
def monitor(source, folder):
    """Block image and analysis file reads during the export, including pathlib."""
    prohibited = {source.resolve()}
    if folder:
        prohibited.update(p.resolve() for p in folder.iterdir())
    attempts = []

    def watch(real):
        def call(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)) and Path(file).resolve() in prohibited:
                attempts.append(Path(file).name)
                raise AssertionError(f"Export reopened {file}")
            return real(file, *args, **kwargs)
        return call
    with patch.object(builtins, "open", watch(builtins.open)), patch.object(io, "open", watch(io.open)), \
            patch.object(os, "open", watch(os.open)):
        yield
    assert not attempts, attempts


class Capture:
    def __init__(self, window, root, temp):
        self.w, self.root, self.temp = window, root, temp
        self.records = []
        self.evidence = temp/"evidence"
        self.evidence.mkdir()

    def relative(self, path):
        return path.relative_to(self.root).as_posix()

    def folder(self, name):
        path = self.root/name
        path.mkdir()
        return path

    def wait(self):
        wait_until(lambda: self.w._worker is None)
        QApplication.processEvents()

    def open(self, path):
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            self.w.open_button.click()
        self.wait()
        assert self.w.status_label.text() == "Baseline recorded"
        assert not self.w.export_button.isEnabled() and self.w._latest_run is None
        self.w.verify_button.click()
        self.wait()
        assert self.w.status_label.text() == "Match" and not self.w.export_button.isEnabled()

    def analyze(self, name, source, *, recovery=False, fragments=False, mismatch=False):
        folder = self.folder(name)
        before = sha(source)
        self.open(source)
        w = self.w
        if recovery:
            view = w.directory_view
            w.tabs.setCurrentWidget(view)
            view.read_button.click()
            self.wait()
            view.table.selectRow(1)
            assert view.selected_entry().name == "?SB_TEST.PDF"
            action = view.recover_button
        else:
            view = w.carving_view
            w.tabs.setCurrentWidget(view)
            assert all(box.isChecked() for box in view.checks.values())
            view.fragments.setChecked(fragments)
            action = view.scan_button
        if mismatch:
            with source.open("r+b") as stream:
                ch = stream.read(1)[0]
                stream.seek(0)
                stream.write(bytes([ch ^ 1]))
        prepared = sha(source)
        assert action.isEnabled()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)):
            action.click()
        self.wait()
        a = w._latest_run
        assert a is not None and w.export_button.isEnabled()
        r = a.record
        assert json.loads((a.folder/"run.json").read_bytes()) == r
        assert before == r["image"]["baseline_sha256"]
        assert prepared == sha(source) == r["image"]["sha256"] and (before != prepared) == mismatch
        assert r["original_comparison"] == "Not performed"
        self.source_info = dict(baseline=before, before_scan=prepared, after_scan=sha(source),
                                deliberate_change=mismatch)
        return a

    def record(self, case, a, request, dest, kind, source_info, check_name=None):
        r = a.record
        path = a.image_path
        assert r["output_count"] == len(r["outputs"])
        assert {p.name for p in dest.iterdir()} == {"summary.pdf", "report.json"}
        assert dest.name == "export_" + request.export_id
        if a.folder:
            raw = a.folder/"run.json"
            assert {p.name for p in a.folder.iterdir()} == {"run.json"} | {o["name"] for o in r["outputs"]}
        else:
            raw = dest.parent/(case+"_memory.json")
            save(raw, r)
        assert json.loads(raw.read_bytes()) == r
        observed = []
        for o in r["outputs"]:
            file = a.folder/o["name"]
            data = file.read_bytes()
            parts = o["source_ranges"] if "source_ranges" in o else [o["source_range"]]
            with path.open("rb") as stream:
                pieces = []
                for left, right in parts:
                    stream.seek(left)
                    pieces.append(stream.read(right-left))
            assert b"".join(pieces) == data
            assert len(data) == o["size"] and sha256(data).hexdigest() == o["sha256"]
            ref = None
            if check_name:
                key = {"png": "PNG", "jpeg": "JPEG", "pdf": "PDF"}[file.suffix[1:]]
                reference = original(key)
                assert data == reference
                ref = sha256(reference).hexdigest()
            observed.append(dict(name=o["name"], source_ranges=parts, same_bytes=True,
                                 size=len(data), sha256=sha(file), reference_sha256=ref))
        item = dict(case=case, kind=kind, expected=EXPECTED_STATES.get(case, "Completed"),
                    analysis=self.relative(raw), export=self.relative(dest),
                    saved_run=bool(a.folder), warning=a.warning or None, binding=a.binding,
                    input=dict(reference=request.reference, prepared_by=request.prepared_by,
                               selection=request.selection, export_id=request.export_id,
                               exported_utc=request.exported_utc),
                    verification=dict(**source_info, after_export=sha(path), file_checks=observed,
                                      export_reopens=0, original_run_unchanged=True))
        assert item["verification"]["after_export"] == source_info["after_scan"]
        self.records.append(item)
        save(dest.parent/(case+"_capture.json"), item)
        print(case, r["image"]["verification"], r["status"], len(observed), request.export_id, flush=True)

    def dialog(self):
        self.w.export_button.click()
        d = self.w._export_dialog
        QApplication.processEvents()
        assert d is not None and d.isVisible()
        return d

    def export(self, case, a, *, number=None, reference="", preparer="", check_name=None, shot=True):
        folder = a.folder.parent
        if number:
            self.w.carving_view.trial.setValue(number)
        d = self.dialog()
        if a.binding:
            assert d.reference.isReadOnly() and d.reference.text() == a.binding["reference"]
        else:
            d.reference.setText(reference)
        d.prepared.setText(preparer)
        if number:
            assert d.trial.value() == number
            d.include.click()
        before = stamp(folder)
        state = self.w._integrity, self.w.time_label.text(), self.w.detail_label.text()
        with monitor(a.image_path, a.folder):
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)):
                d.save.click()
            assert d.job is not None
            wait_until(lambda: d.job is None)
        QApplication.processEvents()
        assert d.status.text() == "Export complete", d.detail.text()
        assert state == (self.w._integrity, self.w.time_label.text(), self.w.detail_label.text())
        assert all(sha(folder/q) == digest for q, digest in before.items())
        if shot:
            assert d.grab().save(str(folder/(case+"_export.png")))
        request, dest = d.request, d.published
        d.reject()
        QApplication.processEvents()
        if shot:
            assert self.w.grab().save(str(folder/(case+"_analysis.png")))
        self.record(case, a, request, dest, "desktop" if not a.binding else "desktop / simulated case",
                    self.source_info, check_name)
        return dest

    def course(self):
        source = self.evidence/"02_working_image.dd"
        with ZipFile(A1) as z, z.open(source.name) as src, source.open("xb") as out:
            shutil.copyfileobj(src, out)
        a = self.analyze("E01", source, recovery=True)
        self.export("E01", a, reference="T6-FAT32", check_name="PDF")
        source = self.evidence/"occupied_cluster_50.img"
        occupied(source)
        self.export("E02", self.analyze("E02", source, recovery=True))
        source = self.evidence/"mixed.dd"
        source.write_bytes(mixed())
        self.export("E03", self.analyze("E03", source), check_name="mixed")
        source = self.evidence/"reversed.dd"
        source.write_bytes(member(A3, source.name))
        a = self.analyze("E04", source, fragments=True)
        self.export("E04", a, reference="T6-PNG", check_name="PNG")
        source = self.evidence/"damaged.dd"
        source.write_bytes(member(A3, source.name))
        a = self.analyze("E05", source, fragments=True)
        self.export("E05_crc", a, number=11)
        self.export("E05_first", a, number=1, shot=False)
        self.export("E05_none", a, shot=False)
        source = self.evidence/"empty.dd"
        source.write_bytes(bytes(4096))
        self.export("E05_empty", self.analyze("E05_empty", source))
        source = self.evidence/"changed.dd"
        source.write_bytes(member(A3, "contiguous.dd"))
        self.export("E06", self.analyze("E06", source, mismatch=True))

    def sessions(self):
        source = self.evidence/"案例 A & B.dd"
        source.write_bytes(layout(payload()))
        a = self.analyze("E08", source, fragments=True)
        self.w.tabs.setCurrentIndex(0)
        assert self.w._latest_run is a
        d = self.dialog()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=""):
            d.save.click()
        assert d.job is None and d.request is None
        d.reject()
        first = self.export("E08_empty", a, shot=False)
        second = self.export("E08_author", a, preparer="Reviewer 1", shot=False)
        assert first != second
        self.export("E08_manual", a, reference="教学示例 A-01", preparer="Analyst <A&B>")
        supplied = replace(a, binding={"case_id": "case-8", "image_id": "image-8",
                                       "reference": "Assigned 08", "analyst": "Course analyst"})
        self.w._latest_run = supplied
        self.export("E08_bound", supplied, preparer="Report reviewer")
        self.w.verify_button.click()
        self.wait()
        assert self.w._latest_run is None and not self.w.export_button.isEnabled()

    def extra(self, case, a, source_info, preparer=""):
        req = ReportRequest(a, "", preparer)
        folder = self.root/case
        before = stamp(folder)
        job = ExportWorker(req, folder)
        with monitor(a.image_path, a.folder):
            job.start()
            assert job.wait(120000)
            state, detail = job.finalize(True)
        assert state == "Export complete", detail
        assert all(sha(folder/f) == x for f, x in before.items())
        self.record(case, a, req, job.output.published, "synthetic / worker", source_info)

    def extra_samples(self):
        for case in ("E07_plan", "E07_read", "E07_cancel", "E07_limit", "E07_setup",
                     "E07_manifest", "E09_files", "E09_trials", "E09_text"):
            folder = self.folder(case)
            source = self.evidence/(case+".dd")
            if case == "E09_text":
                source = source.with_name("测试案例 & "+"long_filename_"*7+"end.dd")
            if case in ("E07_plan", "E07_setup"):
                job = make_recovery(source, source.parent if case == "E07_setup" else folder, case == "E07_plan")
            else:
                if case == "E09_trials":
                    data = full_search_image()
                elif case == "E09_files":
                    damaged = bytearray(png())
                    damaged[29] ^= 1
                    data = png()*64 + bytes(damaged) + png()*64
                else:
                    data = layout(payload()) + png()
                opts = FragmentOptions(max_trials=1) if case == "E07_limit" else FragmentOptions()
                job = make_carving(source, folder, data, opts)
            before = sha(source)
            if case == "E07_read":
                with patch.object(job, "_block", side_effect=ReadCancelled):
                    a = finish(job)
            elif case == "E07_cancel":
                job.run()
                job.cancelled.set()
                a = Analysis(job.finalize(True), source, job.output.published, job.warning)
            elif case == "E07_manifest":
                with patch("src.carving_output.CarvingOutput.publish", side_effect=OSError("Simulated log failure")):
                    a = finish(job)
            elif case == "E09_text":
                message = "Simulated error <file & path> 记录\n" + "verification data "*115 + "END-OF-MESSAGE"
                with patch("src.worker.stable_image", side_effect=OSError(message)):
                    a = finish(job)
            else:
                a = finish(job)
            if case == "E09_files":
                outputs = a.record["outputs"]
                assert len(outputs) == 128 and outputs[-1]["candidate_id"] == 129
            after = sha(source)
            assert before == after
            self.extra(case, a, dict(baseline=before, before_scan=before, after_scan=after, deliberate_change=False),
                       "测试员 李 & <Demo>" if case == "E09_text" else "")
            del a, job

    def faults(self):
        """Exercise actual UI commit decisions, controlled failure points and protected paths."""
        source = self.evidence/"failure.dd"
        source.write_bytes(png())
        a = self.analyze("E10", source)
        folder = a.folder.parent
        before = stamp(a.folder)
        initial = sha(source)
        results = []
        old = self.export("E10_control", a, shot=False)
        old_files = stamp(old)
        # The transaction must reject descendants without touching the original run.
        fake = folder/("run_"+uuid4().hex)
        nested = fake/"nested"
        nested.mkdir(parents=True)
        pending = folder/".pending_test"
        pending.mkdir()
        child = source.parent/"nested"
        child.mkdir(exist_ok=True)
        refs = {"source": source.parent, "child": child, "run": a.folder, "other_run": nested,
                "export": old, "pending": pending}
        link = self.temp/"alias"
        try:
            link.symlink_to(source.parent, target_is_directory=True)
        except OSError as exc:
            results.append(dict(mode="alias", status="Not tested", message=str(exc)))
            refs["alias_simulated"] = link
        else:
            assert link.samefile(source.parent)
            refs["alias"] = link
        output = sys.modules["report_output"].ReportOutput
        write = output.write
        def fail_second(obj, name, data, poll):
            if name == "summary.pdf":
                assert (obj.stage/"report.json").exists()
                raise OSError("Simulated second file failure")
            write(obj, name, data, poll)

        for mode in [*refs, "write", "readback", "conflict", "replaced", "in_progress", "late_cancel", "expired", "close"]:
            if mode == "expired":
                # The replaced session must not receive this job's success.
                assert self.w._latest_run is a
            dest = refs.get(mode, folder)
            d = self.dialog()
            with ExitStack() as ctx:
                ctx.enter_context(monitor(source, a.folder))
                ctx.enter_context(patch.object(QFileDialog, "getExistingDirectory", return_value=str(dest)))
                if mode == "alias_simulated":
                    real_resolve = Path.resolve
                    def resolve(path, *args, **kwargs):
                        return real_resolve(source.parent if path == link else path, *args, **kwargs)
                    ctx.enter_context(patch.object(Path, "resolve", resolve))
                elif mode == "write":
                    ctx.enter_context(patch.object(output, "write", fail_second))
                elif mode == "readback":
                    ctx.enter_context(patch.object(output, "verify", side_effect=OSError("Simulated read-back failure")))
                elif mode == "in_progress":
                    from threading import Event
                    entered, go = Event(), Event()
                    def pause(obj, name, data, poll):
                        if name == "summary.pdf":
                            entered.set()
                            assert go.wait(12)
                            poll()
                        write(obj, name, data, poll)
                    ctx.enter_context(patch.object(output, "write", pause))
                d.save.click()
                job = d.job
                assert job is not None
                if mode == "in_progress":
                    assert entered.wait(12)
                    d.cancel.click()
                    go.set()
                assert job.wait(20000)
                if mode == "late_cancel":
                    d.cancel.click()
                elif mode == "expired":
                    self.w._latest_run = None
                elif mode == "conflict":
                    job.output.target.mkdir()
                    (job.output.target/"keep").write_bytes(b"prior")
                elif mode == "replaced":
                    job.output.stage.rename(self.temp/"relocated")
                    job.output.stage.mkdir()
                    (job.output.stage/"keep").write_bytes(b"foreign")
                elif mode == "close":
                    self.w.close()
                wait_until(lambda: job.decision is not None)
            status, message = job.decision
            assert job.finalize(True) == job.decision
            cancelled = mode in ("late_cancel", "in_progress", "expired", "close")
            assert status == ("Export cancelled" if cancelled else "Export failed"), (mode, message)
            if job.output:
                assert job.output.published is None
                if mode == "conflict":
                    assert (job.output.target/"keep").read_bytes() == b"prior"
                else:
                    assert not job.output.target.exists()
                if mode == "replaced":
                    assert (job.output.stage/"keep").read_bytes() == b"foreign"
                else:
                    assert not job.output.stage.exists()
            assert stamp(old) == old_files and stamp(a.folder) == before and sha(source) == initial
            results.append(dict(mode=mode, status=status, message=message, published=False,
                                original_unchanged=True, old_export_unchanged=True))
            if mode == "expired":
                assert self.w._export_dialog is None
                self.w._latest_run = a
                self.w._buttons()
            elif mode == "close":
                wait_until(lambda: not self.w.isVisible())
            else:
                if mode == "write":
                    assert d.grab().save(str(folder/"E10_failure.png"))
                    # A failed export must be retryable on the same dialog.
                    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)), monitor(source, a.folder):
                        d.save.click()
                        wait_until(lambda: d.job is None)
                    assert d.status.text() == "Export complete"
                    self.record("E10_retry", a, d.request, d.published, "desktop", self.source_info)
                d.reject()
            QApplication.processEvents()
        if link.is_symlink():
            link.unlink()
        save(folder/"faults.json", results)
        print("E10", len(results), "fault checks", flush=True)


def drive():
    w = next(w for w in QApplication.topLevelWidgets() if w.windowTitle() == "ForensicScope")
    if sys.platform == "win32":
        assert QApplication.platformName() == "windows"
    w.resize(1000, 680)
    QApplication.processEvents()
    assert w.width() <= 1000 and w.height() <= 680
    assert w.tabs.count() == 5 and w.tabs.currentIndex() == 0
    for button in (w.open_button, w.verify_button, w.export_button, w.cancel_button):
        assert button.isVisible() and w.rect().contains(button.geometry())
    w.resize(1220, 858)
    w.carving_view.split.setSizes([660, 480])
    try:
        with tempfile.TemporaryDirectory(dir=PROJECT/"tests", prefix="T6_") as temp:
            run = Capture(w, ROOT, Path(temp))
            run.course()
            run.sessions()
            run.extra_samples()
            run.faults()
            save(ROOT/"cases.json", run.records)
            print("Captured", len(run.records), "report pairs", flush=True)
    finally:
        w.close()
        wait_until(lambda: not w.isVisible() and w._worker is None and w._export_dialog is None)
    return 0


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable independent checks with -O.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path, required=True)
    ROOT = parser.parse_args().evidence_dir.resolve()
    ROOT.mkdir()
    print(ROOT.name, flush=True)
    sys.path.insert(0, str(PROJECT/"src"))
    show = QMainWindow.show
    show_dialog = QDialog.show

    def hidden_window(window):
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        show(window)

    def hidden_dialog(dialog):
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        show_dialog(dialog)

    with patch.object(QApplication, "exec", staticmethod(drive)), \
            patch.object(QMainWindow, "show", hidden_window), patch.object(QDialog, "show", hidden_dialog):
        runpy.run_path(str(PROJECT/"src"/"main.py"), run_name="__main__")
