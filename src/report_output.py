"""Private two-file transaction. Only the owner of the active run may commit it."""

import json
import os
from pathlib import Path
import re
from tempfile import mkdtemp
from threading import Event

from PySide6.QtCore import QThread, Signal

if __package__:
    from .run_report import build_report, encode_report
    from .report_pdf import render_pdf
else:
    from run_report import build_report, encode_report
    from report_pdf import render_pdf


class ExportCancelled(Exception):
    pass


def _identity(path):
    s = path.stat(follow_symlinks=False)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def _root(folder, analysis):
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError("Choose an existing folder.")
    image = analysis.image_path
    # A missing source must not prevent export of a read failure. Keep the
    # previously resolved locations even if a link was removed or redirected.
    for banned in {image.parent.resolve(), image.resolve().parent, *analysis.protected}:
        if root.is_relative_to(banned) or (banned.exists() and any(
                os.path.samefile(banned, p) for p in (root, *root.parents))):
            raise ValueError("Choose a destination outside the evidence directory.")
    run = Path(analysis.folder).resolve() if analysis.folder else None
    if run and root.is_relative_to(run):
        raise ValueError("Choose a folder outside the original run.")
    for location in (Path(folder).absolute(), root):
        for path in (location, *location.parents):
            name = path.name.lower()
            if (name.startswith(".pending_") or re.fullmatch(r"(run|export)_[a-f0-9]{32}", name)
                    or (path/"run.json").is_file() or (path/"report.json").is_file()):
                raise ValueError("Choose a folder outside analysis, export and staging directories.")
    return root


class ReportOutput:
    def __init__(self, folder, request):
        if not re.fullmatch("[0-9a-f]{32}", request.export_id):
            raise ValueError("Invalid export ID.")
        self.folder, self.analysis = Path(folder), request.analysis
        self.root = _root(folder, request.analysis)
        self.root_id = _identity(self.root)[:2]
        self.target = self.root/("export_" + request.export_id)
        if os.path.lexists(self.target):
            raise FileExistsError("Export already exists.")
        self.stage = Path(mkdtemp(prefix=".pending_report_", dir=self.root))
        self.stage_id = _identity(self.stage)[:2]
        self.owned = {}
        self.published = None
        self.verified = False

    def _check(self):
        if (self.published or self.root_id != _identity(self.root)[:2]
                or self.stage_id != _identity(self.stage)[:2]
                or self.stage.resolve(strict=True) != self.stage):
            raise OSError("Export directory changed.")
        if set(self.stage.iterdir()) != self.owned.keys():
            raise OSError("Unexpected staging contents.")
        for path, identity in self.owned.items():
            if path.is_symlink() or _identity(path) != identity:
                raise OSError("Staged file changed.")

    def write(self, name, data, poll):
        if name not in ("report.json", "summary.pdf"):
            raise ValueError("Invalid export filename.")
        self._check()
        path = self.stage/name
        handle_id = None
        try:
            with path.open("xb") as stream:
                st = os.fstat(stream.fileno())
                handle_id = st.st_dev, st.st_ino
                for start in range(0, len(data), 1 << 18):
                    poll()
                    block = data[start:start+(1 << 18)]
                    if stream.write(block) != len(block):
                        raise OSError("Short report write.")
                stream.flush()
        finally:
            # On Windows the mtime is final only once the handle closes.
            if handle_id is not None and _identity(path)[:2] == handle_id:
                self.owned[path] = _identity(path)
        final = _identity(path)
        if final[:2] != handle_id or final[2] != len(data):
            raise OSError("Export length or file identity changed.")
        self.owned[path] = final

    def verify(self, report, pdf, pages, poll):
        self._check()
        poll()
        saved = json.loads((self.stage/"report.json").read_bytes())
        if saved != report:
            raise OSError("JSON read-back differs from the finalized report.")
        poll()
        actual = (self.stage/"summary.pdf").read_bytes()
        if (not actual.startswith(b"%PDF-") or not actual.rstrip().endswith(b"%%EOF")
                or actual != pdf or pages < 1 or len(re.findall(rb"/Type\s*/Page\b", actual)) != pages):
            raise OSError("PDF read-back or page count failed.")
        self._check()
        self.verified = True

    def publish(self):
        self._check()
        if not self.verified or len(self.owned) != 2 or _root(self.folder, self.analysis) != self.root:
            raise OSError("No verified report pair for this destination.")
        if os.path.lexists(self.target):
            raise FileExistsError("Existing export preserved.")
        # Windows rename to an existing directory fails, including an empty one.
        self.stage.rename(self.target)
        self.published = self.target

    def abandon(self):
        if self.published is None:
            self._check()
            for path in self.owned:
                if _identity(path) != self.owned[path]:
                    raise OSError("File identity changed during cleanup.")
                path.unlink()
            self.stage.rmdir()


class ExportWorker(QThread):
    phase = Signal(str)

    def __init__(self, request, folder, parent=None):
        super().__init__(parent)
        self.request, self.folder = request, folder
        self.cancelled = Event()
        self.output = self.decision = None
        self.error = ""
        self.ready = False

    def poll(self):
        if self.cancelled.is_set():
            raise ExportCancelled

    def run(self):
        try:
            self.poll()
            self.phase.emit("Checking the finalized run")
            report = build_report(self.request, self.poll)
            self.output = ReportOutput(self.folder, self.request)
            self.phase.emit("Writing the JSON log")
            self.output.write("report.json", encode_report(report, self.poll), self.poll)
            self.phase.emit("Preparing the PDF summary")
            pdf, pages = render_pdf(report["common"], self.poll)
            self.output.write("summary.pdf", pdf, self.poll)
            self.phase.emit("Verifying both files")
            self.output.verify(report, pdf, pages, self.poll)
            self.poll()
            self.ready = True
        except ExportCancelled:
            self.cancelled.set()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def finalize(self, current):
        """Called after thread exit, while the UI owns the publication decision."""
        if self.decision is not None:
            return self.decision
        status, detail = "Export failed", self.error
        if not current or self.cancelled.is_set():
            status, detail = "Export cancelled", "No new report was published."
        elif self.ready:
            try:
                self.output.publish()
                status, detail = "Export complete", str(self.output.published)
            except (OSError, ValueError) as exc:
                detail = str(exc)
        if self.output and not self.output.published:
            try:
                self.output.abandon()
            except OSError as exc:
                detail += f" Check staging directory {self.output.stage}. {exc}"
        self.decision = status, detail
        return self.decision
