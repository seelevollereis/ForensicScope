"""Export the latest finalized analysis without changing the verification display."""

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout)
if __package__:
    from .report_output import ExportWorker
    from .run_report import ReportRequest
else:
    from report_output import ExportWorker
    from run_report import ReportRequest


def _label(value):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(str(value))
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class ReportDialog(QDialog):
    def __init__(self, owner, analysis, selected=None, *, history=None, valid=None):
        super().__init__(history if history is not None else owner)
        self.historical = valid
        self.owner, self.analysis = owner, analysis
        self.job = self.request = self.published = None
        self.closing = False
        self.setWindowTitle("Export Run")
        self.setWindowModality(Qt.WindowModal)
        self.resize(580, 490)
        layout = QVBoxLayout(self)
        title = _label("Selected historical run" if history else "Latest analysis run")
        font = title.font()
        font.setBold(True)
        font.setPointSize(14)
        title.setFont(font)
        layout.addWidget(title)
        form = QFormLayout()
        layout.addLayout(form)
        r = analysis.record
        self.run_id = r["run_id"]
        for label, value in (("Image", r["image"]["name"]), ("Run ID", self.run_id),
                             ("Method", analysis.method), ("Ended UTC", r["ended_utc"]),
                             ("Verification", r["image"]["verification"]),
                             ("Run status", r["status"]), ("Files published", r["output_count"])):
            form.addRow(label, _label(value))
        if not analysis.folder or analysis.warning:
            form.addRow("Record", _label(analysis.warning or "Memory only"))
        if history:
            form.addRow("History", _label("Viewing the database copy. External files were not rechecked."))
        self.reference = QLineEdit()
        self.prepared = QLineEdit()
        self.reference.setPlaceholderText("Optional · provided at export")
        self.prepared.setPlaceholderText("Optional · summary preparer")
        binding = analysis.binding
        if binding:
            self.reference.setText(binding.get("reference") or "")
            self.reference.setReadOnly(True)
            form.addRow("Analyst (bound to run)", _label(binding.get("analyst") or "Not recorded"))
        form.addRow("Case reference", self.reference)
        form.addRow("Prepared by", self.prepared)
        self.include = QCheckBox("Include inspected join")
        self.candidate, self.trial = QComboBox(), QSpinBox()
        self.attempts = {row["id"]: len(row["trials"]) for row in r.get("candidates", [])
                         if row.get("trials")}
        for key in self.attempts:
            self.candidate.addItem(f"Candidate {key}", key)
        if self.attempts:
            form.addRow(self.include)
            line = QHBoxLayout()
            line.addWidget(self.candidate)
            line.addWidget(self.trial)
            form.addRow("Inspected join", line)
            self.candidate.currentIndexChanged.connect(self._limits)
            self.include.toggled.connect(self._controls)
            if selected and selected[0] in self.attempts:
                self.candidate.setCurrentIndex(self.candidate.findData(selected[0]))
            self._limits()
            if selected and selected[0] in self.attempts:
                self.trial.setValue(selected[1])
        else:
            self.include.hide()
        layout.addWidget(_label("The PDF and JSON may contain sensitive names and error paths. "
                                "File digests refer to the analysis, with no new image read."))
        self.status = _label("Choose a destination outside the image and run folders.")
        self.detail = _label("")
        layout.addWidget(self.status)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        actions.addStretch()
        self.save = QPushButton("Choose folder and export")
        self.cancel = QPushButton("Close")
        actions.addWidget(self.save)
        actions.addWidget(self.cancel)
        layout.addLayout(actions)
        self.save.clicked.connect(self.choose)
        self.cancel.clicked.connect(self._cancel)
        self._controls()

    def _limits(self):
        n = self.attempts[self.candidate.currentData()]
        self.trial.setRange(1, n)
        self.trial.setPrefix("Join ")
        self.trial.setSuffix(f" of {n}")

    def _controls(self):
        idle = self.job is None
        for widget in (self.save, self.reference, self.prepared):
            widget.setEnabled(idle)
        self.include.setEnabled(idle and bool(self.attempts))
        for widget in (self.candidate, self.trial):
            widget.setEnabled(idle and self.include.isChecked())
        self.cancel.setText("Close" if idle else "Cancel export")
        self.cancel.setEnabled(idle or not self.job.cancelled.is_set())

    def _active(self):
        return (not self.closing and not self.owner._closing and self.owner._worker is None
                and self.owner._export_dialog is self
                and (self.historical() if self.historical else self.owner._latest_run is self.analysis)
                and self.analysis.record["run_id"] == self.run_id)

    def _inputs(self):
        selection = (self.candidate.currentData(), self.trial.value()) if self.include.isChecked() else None
        return self.reference.text(), self.prepared.text(), selection

    @Slot()
    def choose(self):
        if self.job or not self._active():
            return
        values = self._inputs()
        case = self.owner.cases.case
        if case:
            try:
                case.check()
            except (ValueError, OSError) as exc:
                self.detail.setText(str(exc))
                return
        folder = QFileDialog.getExistingDirectory(self, "Select an export folder outside evidence and runs",
                                                   str(case.root/"exports") if case else "")
        if not folder or self.job or not self._active() or values != self._inputs():
            return
        self.request = ReportRequest(self.analysis, *values)
        self.published = None
        self.detail.clear()
        self.status.setText("Preparing export")
        self.job = ExportWorker(self.request, folder, self)
        self.job.phase.connect(self._phase)
        self.job.finished.connect(self._finished)
        self._controls()
        self.job.start()

    @Slot(str)
    def _phase(self, message):
        if self.job is self.sender() and self.job and not self.job.cancelled.is_set():
            self.status.setText(message)

    @Slot()
    def _finished(self):
        job = self.job
        if not job or self.sender() is not job:
            return
        job.wait()
        current = self._active() and job.request is self.request
        status, detail = job.finalize(current)
        self.job = None
        if current:
            self.status.setText(status)
            self.detail.setText(detail)
            self.published = job.output.published if job.output else None
        job.deleteLater()
        self._controls()
        if self.closing or not current:
            self.reject()

    def _cancel(self):
        if self.job:
            self.job.cancelled.set()
            self.status.setText("Cancelling export")
            self._controls()
        else:
            self.reject()

    def reject(self):
        if self.job:
            self.closing = True
            self._cancel()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.job:
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
