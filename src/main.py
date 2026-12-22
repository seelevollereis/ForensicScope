"""ForensicScope desktop entry point."""

import sys
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QFontDatabase, QFontMetrics
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
    QTabWidget, QWidget,
)

if __package__:
    from .carving import CarvingPlan
    from .carving_view import CarvingView
    from .directory_view import DirectoryView
    from .fat32 import parse_fat32_bpb
    from .mbr import SECTOR_SIZE, VerifiedPartition
    from .partition_view import PartitionView
    from .report_dialog import ReportDialog
    from .case_worker import CaseSession
    from .volume_view import VolumeView
    from .worker import CarvingWorker, DirectoryWorker, HashWorker, RecoveryWorker
else:
    from carving import CarvingPlan
    from carving_view import CarvingView
    from directory_view import DirectoryView
    from fat32 import parse_fat32_bpb
    from mbr import SECTOR_SIZE, VerifiedPartition
    from partition_view import PartitionView
    from report_dialog import ReportDialog
    from case_worker import CaseSession
    from volume_view import VolumeView
    from worker import CarvingWorker, DirectoryWorker, HashWorker, RecoveryWorker


def _candidate_ranges(report):
    return tuple((entry.slot, entry.start, entry.end) for entry in report.entries
                 if entry.slot in report.candidate_slots)


def _label(text="", *, bold=False):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    if bold:
        font = label.font()
        font.setBold(True)
        label.setFont(font)
    return label


def _field(name, *, digest=False):
    field = QLineEdit()
    field.setAccessibleName(name)
    field.setReadOnly(True)
    field.setMinimumHeight(32)
    if digest:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(10)
        field.setFont(font)
        # Leave room for the whole digest, including frame and text margins.
        field.setMinimumWidth(field.fontMetrics().horizontalAdvance("0" * 64) + 22)
    return field


def _group(title, rows):
    group = QGroupBox(title) if title else QWidget()
    layout = QGridLayout(group)
    layout.setContentsMargins(16, 12, 16, 12)
    layout.setHorizontalSpacing(14)
    layout.setVerticalSpacing(8)
    layout.setColumnMinimumWidth(0, QFontMetrics(group.font()).horizontalAdvance("Baseline SHA-256") + 18)
    layout.setColumnStretch(1, 1)
    for i, (caption, widget) in enumerate(rows):
        label = _label(caption)
        label.setBuddy(widget)
        layout.addWidget(label, i, 0)
        layout.addWidget(widget, i, 1)
    return group


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ForensicScope")
        self.resize(1000, 680)
        self.baseline = None
        self._baseline_ranges = ()
        self._boot_sectors: dict[VerifiedPartition, bytes] = {}
        self._worker: HashWorker | DirectoryWorker | RecoveryWorker | CarvingWorker | None = None
        self._carving_id = None
        self._latest_run = None
        self._export_dialog = None
        self._directory_id = 0
        self._closing = False

        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = _label("Image analysis", bold=True)
        font = title.font()
        font.setPointSize(17)
        title.setFont(font)
        header.addWidget(title)
        header.addStretch()
        self.open_button = QPushButton("Open Image")
        self.verify_button = QPushButton("Verify Again")
        self.cancel_button = QPushButton("Cancel")
        self.export_button = QPushButton("Export Run")
        self.export_button.clicked.connect(self.export_run)
        for button in (self.open_button, self.verify_button, self.export_button, self.cancel_button):
            button.setMinimumSize(button.sizeHint().width() + 22, 34)
            header.addWidget(button)
        layout.addLayout(header)
        self.cases = CaseSession(self, header, layout)

        self.name_field = _field("File Name")
        self.path_field = _field("Full Path")
        self.size_label = _label()
        self.access_label = _label()
        layout.addWidget(_group("Image details", [
            ("File Name", self.name_field), ("Full Path", self.path_field),
            ("Size", self.size_label), ("Access", self.access_label),
        ]))

        self.baseline_field = _field("Baseline SHA-256", digest=True)
        self.current_field = _field("Current SHA-256", digest=True)
        self.tabs = QTabWidget()
        self.tabs.addTab(_group("", [
            ("Baseline SHA-256", self.baseline_field),
            ("Current SHA-256", self.current_field),
        ]), "SHA-256 comparison")
        self.partition_view = PartitionView()
        self.tabs.addTab(self.partition_view, "Partition Information")
        self.volume_view = VolumeView()
        self.tabs.addTab(self.volume_view, "Volume Information")
        self.directory_view = DirectoryView()
        self.tabs.addTab(self.directory_view, "Root Directory")
        self.carving_view = CarvingView()
        self.tabs.addTab(self.carving_view, "File Carving")
        self.carving_view.scan_button.clicked.connect(self.scan_image)
        self.carving_view.changed.connect(self._buttons)
        self.directory_view.read_button.clicked.connect(self.read_directory)
        self.directory_view.recover_button.clicked.connect(self.recover_selected)
        self.directory_view.table.selectionModel().selectionChanged.connect(self._recovery_selection_changed)
        self.partition_view.table.itemSelectionChanged.connect(self._refresh_volume)
        layout.addWidget(self.tabs, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status_label = _label(bold=True)
        self.time_label = _label()
        self.detail_label = _label()
        self.detail_label.setWordWrap(True)
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(_group("Verification", [
            ("Progress", self.progress), ("Status", self.status_label),
            ("UTC Time", self.time_label), ("Details", self.detail_label),
        ]))
        self.open_button.clicked.connect(self.choose_image)
        self.verify_button.clicked.connect(self.verify_again)
        self.cancel_button.clicked.connect(self.cancel_read)
        self._status("Ready", "Open a local .dd or .img file to record its SHA-256 baseline.")
        self._buttons()

    def clear_case_image(self):
        self.baseline = self._latest_run = self._carving_id = None
        self._baseline_ranges = ()
        self._directory_id += 1
        self._boot_sectors.clear()
        self.partition_view.clear("Open an image")
        self.volume_view.set_state("Verification required")
        self.directory_view.reset()
        self.carving_view.reset()
        for field in (self.name_field,self.path_field,self.size_label,self.access_label,
                      self.baseline_field,self.current_field):
            field.clear()
            field.setToolTip("")
        self.progress.setValue(0)
        self._status("Ready","Open a local .dd or .img file to record its SHA-256 baseline.")

    def _buttons(self):
        self.cases.controls()
        idle = self.cases.idle()
        self.export_button.setEnabled(idle and not self._closing and self._latest_run is not None)
        self.carving_view.controls(idle and not self._closing, self._can_scan(),
                                   self.baseline.size if self.baseline else None)
        self.partition_view.table.setEnabled(idle)
        self.directory_view.table.setEnabled(idle)
        self.directory_view.recover_button.setEnabled(self._recovery_choice() is not None)
        self.directory_view.read_button.setEnabled(self._can_scan() and self._directory_layout() is not None)
        self.open_button.setEnabled(idle)
        self.verify_button.setEnabled(idle and self.baseline is not None and not self.cases.unsaved)
        self.cancel_button.setEnabled(self._worker is not None and not self._worker.cancelled.is_set())

    def _remember(self, worker, report):
        if not self._closing:
            self._latest_run = self.cases.snapshot(worker, report)

    @Slot()
    def export_run(self):
        record = self._latest_run
        if not record or not self.cases.idle():
            return
        view = self.carving_view
        selection = None
        if view.report is record.record:
            selected = view.table.selectionModel().selectedRows()
            if selected:
                row = view.model.rows[selected[0].row()]
                if row.get("trials"):
                    selection = row["id"], view.trial.value()
        self.show_export(ReportDialog(self, record, selection))

    def show_export(self, dialog):
        self._export_dialog = dialog
        dialog.finished.connect(self._export_closed)
        self._buttons()
        dialog.show()

    @Slot(int)
    def _export_closed(self, result):
        dialog = self._export_dialog
        if dialog and self.sender() is dialog:
            self._export_dialog = None
            dialog.deleteLater()
            self._buttons()
            if self._closing:
                QTimer.singleShot(0, self.close)

    def _status(self, state, detail, timestamp=None):
        self._integrity = state
        self.status_label.setText(state)
        self.detail_label.setText(detail)
        self.time_label.setText(timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds"))

    @Slot()
    def choose_image(self):
        if not self.cases.idle():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Image", "", "Raw disk images (*.dd *.img *.DD *.IMG)"
        )
        if path:
            self.open_image(path)

    def open_image(self, path):
        if self.cases.busy or self._export_dialog or self._closing:
            return
        if path:
            self._interrupt_recovery()
            if isinstance(self._worker, CarvingWorker):
                self.cancel_read()
        if self._worker is not None or not path:
            return
        if not self.cases.allow_loss():
            return
        self.cases.unsaved = self.cases.image_id = None
        if self.cases.case:
            self.cases.notice("Reading image for registration…")
        self.baseline = None
        self._baseline_ranges = ()
        self.baseline_field.clear()
        self.baseline_field.setToolTip("")
        path = Path(path).absolute()
        self.name_field.setText(path.name)
        self.path_field.setText(str(path))
        self.path_field.setCursorPosition(0)
        self._start(path)

    @Slot()
    def verify_again(self):
        if self.cases.busy or self.cases.unsaved or self._export_dialog or self._closing:
            return
        self._interrupt_recovery()
        if isinstance(self._worker, CarvingWorker):
            self.cancel_read()
        if self._worker is None and self.baseline is not None:
            self._start(self.baseline.path)

    def _start(self, path):
        self.carving_view.reset()
        self._carving_id = None
        ranges = tuple((start, start + SECTOR_SIZE) for _, start, _ in self._baseline_ranges)
        self._boot_sectors.clear()
        self.directory_view.reset()
        self.volume_view.set_state("Verifying" if self.baseline else "Verification required")
        self.partition_view.clear("Reading image…")
        self.size_label.clear()
        self.access_label.clear()
        self.current_field.clear()
        self.progress.setValue(0)
        if self.baseline is None:
            self._status("Recording baseline", "Reading the image in read-only mode.")
        else:
            self._status("Verifying", "Reading the image again and comparing it with the original baseline.")
        self._launch(HashWorker(path, self, capture_ranges=ranges))

    def _launch(self, worker):
        if isinstance(worker, (HashWorker, CarvingWorker, RecoveryWorker)):
            self._latest_run = None
        self._worker = worker
        self.setFocus()
        self._buttons()
        worker.opened.connect(self._opened)
        worker.progress.connect(self._progress)
        worker.finished.connect(self._finished)
        worker.start()

    def _can_scan(self):
        return (self.baseline is not None and self._integrity == "Match"
                and self.cases.idle() and not self.cases.unsaved
                and (not self.cases.case or self.cases.image_id is not None))

    @Slot()
    def scan_image(self):
        view = self.carving_view
        baseline, options = self.baseline, view.options()
        if not self._can_scan() or not options[0]:
            return
        folder = (self.cases.case.root/"runs" if self.cases.case else
                  QFileDialog.getExistingDirectory(self, "Select an output folder outside the evidence directory"))
        if (not folder or not self._can_scan() or self.baseline is not baseline
                or view.options() != options):
            return
        plan = CarvingPlan(baseline, *options)
        worker = CarvingWorker(plan, folder, self)
        self.cases.prepare(worker, lambda:self._begin_scan(worker),
                           lambda:self._can_scan() and view.options() == options)

    def _begin_scan(self, worker):
        view = self.carving_view
        self._carving_id = worker.plan.run_id
        view.reset("Scanning the whole image and checking candidate boundaries…")
        self.current_field.clear()
        self.progress.setValue(0)
        self._status("Verifying", "Scanning the image and comparing it with the original baseline.")
        worker.checking_joins.connect(self._checking_joins)
        self._launch(worker)

    @Slot(int)
    def _checking_joins(self, count):
        if self._active_signal():
            self.carving_view.checking(count)
            self.detail_label.setText("Image read complete. Checking PNG joins before publication.")

    def _apply_carving_result(self, worker):
        bound = self.baseline is worker.baseline and self._carving_id == worker.plan.run_id
        report = worker.finalize(bound and self.cases.current(worker) and not self._closing)
        if not bound:
            return
        self._carving_id = None
        self._remember(worker, report)
        state = worker.verification
        if worker.result:
            self.current_field.setText(worker.result.sha256)
        if state == "Match":
            detail = "The full image matches the original SHA-256 and byte count."
        else:
            detail = ("The image differs from the baseline." if state == "Mismatch"
                      else "No stable image digest was obtained.")
            detail += " Verify the image again."
            self._boot_sectors.clear()
            self.partition_view.clear(state)
            self.volume_view.set_state("Verification required")
            self.directory_view.reset()
        self._status(state, detail, worker.result.timestamp if worker.result else None)
        self.carving_view.display(report, worker.output.published if worker.output else None, worker.warning)

    def _directory_layout(self):
        layout = self.volume_view.current_layout
        if (self._integrity == "Match" and self.baseline is not None and layout is not None
                and layout.source == self.partition_view.verified_partition
                and (layout.source.sha256, layout.source.image_size) == (self.baseline.sha256, self.baseline.size)):
            return layout
        return None

    def _recovery_choice(self):
        view = self.directory_view
        entry = view.selected_entry()
        result = view.result
        layout = self._directory_layout()
        if (not self._can_scan() or entry is None or not entry.candidate
                or layout is None or result.task_id != self._directory_id
                or result.chain.layout is not layout or result.chain.error):
            return None
        return self.baseline, result, entry

    def _interrupt_recovery(self):
        if isinstance(self._worker, RecoveryWorker):
            self.cancel_read()

    @Slot()
    def _recovery_selection_changed(self):
        self._interrupt_recovery()
        self.directory_view.recover_button.setEnabled(self._recovery_choice() is not None)

    @Slot()
    def recover_selected(self):
        choice = self._recovery_choice()
        if choice is None:
            return
        folder = (self.cases.case.root/"runs" if self.cases.case else
                  QFileDialog.getExistingDirectory(self, "Select an output folder outside the evidence directory"))
        after = self._recovery_choice()
        if not folder or after is None or any(a is not b for a, b in zip(choice, after)):
            return
        worker = RecoveryWorker(*choice, folder, self)
        def still_selected():
            selection = self._recovery_choice()
            return selection and all(a is b for a,b in zip(choice,selection))
        self.cases.prepare(worker, lambda:self._begin_recovery(worker), still_selected)

    def _begin_recovery(self, worker):
        self._before_recovery = (self._integrity, self.detail_label.text(), self.time_label.text(),
                                 self.current_field.text(), self.progress.value())
        self.directory_view.begin_recovery()
        self.current_field.clear()
        self.progress.setValue(0)
        self._status("Verifying", "Checking the selected file and the complete image.")
        worker.stage.connect(self._directory_stage)
        self._launch(worker)

    def _apply_recovery_result(self, worker):
        view = self.directory_view
        directory = worker.directory
        bound = (self.baseline is worker.baseline and view.result is directory
                 and directory.task_id == self._directory_id
                 and self.volume_view.current_layout is directory.chain.layout
                 and self.partition_view.verified_partition == directory.source)
        selected = bound and view.selected_entry() is worker.entry
        report = worker.finalize(selected and self.cases.current(worker) and not self._closing)
        if not bound:
            # A different session owns the widgets. Never restore rows from this job.
            if self.baseline is worker.baseline and view.result is directory:
                self._status("Not verified", "The selection changed. Verify the image again.")
                self._boot_sectors.clear()
                self.partition_view.clear("Not verified")
                self.volume_view.set_state("Verification required")
                view.reset()
            return
        state = worker.verification
        if state == "Not started":
            old, message, timestamp, digest, progress = self._before_recovery
            self.current_field.setText(digest)
            self.progress.setValue(progress)
            self._status(old, message, timestamp)
        elif state == "Match":
            self.current_field.setText(worker.result.sha256)
            self._status(state, "The full image matches the original SHA-256 and byte count.",
                         worker.result.timestamp)
        else:
            if worker.result is not None:
                self.current_field.setText(worker.result.sha256)
            detail = ("The image differs from the baseline." if state == "Mismatch"
                      else "No stable image digest was obtained.")
            self._status(state, detail + " Verify the image again.",
                         worker.result.timestamp if worker.result else None)
            self._boot_sectors.clear()
            self.partition_view.clear(state)
            self.volume_view.set_state("Verification required")
            view.clear(state, detail)
        if selected:
            self._remember(worker, report)
            folder = worker.output.published if worker.output else None
            view.show_recovery(report, folder, worker.warning)
        elif view.result is directory:
            view._selection()

    @Slot()
    def read_directory(self):
        if self.cases.busy or self.cases.unsaved or self._export_dialog or self._closing:
            return
        self._interrupt_recovery()
        if self._worker is not None:
            return
        layout = self._directory_layout()
        if layout is None:
            return
        self._directory_id += 1
        worker = DirectoryWorker(self.baseline, layout, self._directory_id, self)
        self.directory_view.clear("Reading root directory", "Checking the root directory chain")
        self.current_field.clear()
        self.progress.setValue(0)
        self._status("Verifying", "Checking the current image against the original baseline.")
        worker.stage.connect(self._directory_stage)
        self._launch(worker)

    @Slot(str)
    def _directory_stage(self, message):
        if self._active_signal():
            self.directory_view.details.setPlainText(message)

    def _apply_directory_result(self, worker):
        result = worker.result
        cancelled = worker.cancelled.is_set()
        view = self.directory_view
        current = (worker.task_id == self._directory_id and self.baseline is worker.baseline
                   and self.volume_view.current_layout is worker.layout
                   and self.partition_view.verified_partition == worker.layout.source)

        if result is not None and current:
            self.current_field.setText(result.sha256)
            if (result.sha256, result.size) == (self.baseline.sha256, self.baseline.size):
                self._status("Match", "The full image matches the original SHA-256 and byte count.",
                             result.timestamp)
                # A cancellation during decoding must discard even a queued success.
                if cancelled:
                    view.clear("Cancelled", "Verification finished. No directory rows were committed.")
                elif worker.plan is not None and worker.plan.error:
                    view.clear(worker.plan.error, worker.plan.diagnostic,
                               f"Slot {worker.layout.source.slot}   ·   Root {worker.layout.root_cluster}")
                elif (worker.directory is not None and worker.directory.task_id == worker.task_id
                      and worker.directory.chain is worker.plan):
                    view.display(worker.directory)
                else:
                    view.clear("Analysis error", worker.error or "No complete directory result.")
                return
            state, detail = "Mismatch", "The image differs from the baseline. Verify the original image again."
            self._status(state, detail, result.timestamp)
        elif cancelled or not current:
            state, detail = "Cancelled", "No directory was committed. Verify the image again."
            self._status(state, detail)
        else:
            state, detail = "Not verified", worker.error or "The directory read was interrupted."
            self._status(state, detail)
        self._boot_sectors.clear()
        self.partition_view.clear(state)
        self.volume_view.set_state("Verification required", detail)
        view.clear(state, detail)

    def _active_signal(self):
        worker = self._worker
        return worker is not None and self.sender() is worker and not worker.cancelled.is_set()

    @Slot(object)
    def _opened(self, size):
        if self._active_signal():
            mib = f"{size / (1 << 20):,.6f}".rstrip("0").rstrip(".")
            self.size_label.setText(f"{size:,} bytes ({mib} MiB)")
            self.access_label.setText("Read Only")

    @Slot(int)
    def _progress(self, percent):
        if self._active_signal():
            self.progress.setValue(percent)

    @Slot()
    def cancel_read(self):
        if self._worker is not None:
            self._worker.cancelled.set()
            self._buttons()
            self._status("Cancelling", "Waiting for the current read to finish.")

    @Slot()
    def _refresh_volume(self):
        if isinstance(self._worker, CarvingWorker):
            return
        if isinstance(self._worker, (DirectoryWorker, RecoveryWorker)):
            # Covers programmatic changes while the selection widget is locked.
            self.cancel_read()
            return
        self.directory_view.reset()
        if self._worker is not None or not self.partition_view.verified:
            return
        source = self.partition_view.verified_partition
        if source is None:
            report = self.partition_view.report
            if report and report.candidate_slots:
                self.volume_view.set_state("Select a FAT32 candidate",
                                           "Select a candidate row in Partition Information.")
            else:
                self.volume_view.set_state("No eligible partition",
                                           "See Partition Information for the MBR diagnosis.")
            return
        sector = self._boot_sectors.get(source)
        if sector is None:
            self.volume_view.set_state("Verify again to capture this volume", source=source)
            return
        try:
            # Only this selected, verified, in-memory sector is interpreted.
            result = parse_fat32_bpb(sector, source)
        except Exception as exc:
            self.volume_view.set_state("Analysis error", f"{type(exc).__name__}: {exc}", source)
            return
        self.volume_view.display(source, result)
        self.directory_view.reset(result.layout)

    def _accept_verified(self, result, report):
        current = _candidate_ranges(report)
        if current == self._baseline_ranges:
            captured = dict(result.captures)
            for slot, start, end in current:
                if start in captured:
                    source = VerifiedPartition(result.sha256, result.size, slot, start, end)
                    self._boot_sectors[source] = captured[start]
        elif current:
            # A failed baseline MBR parse may have left us without capture targets.
            self._baseline_ranges = current
        self.partition_view.display(self.baseline, report, verified=True)
        # PartitionView blocks selection signals when it selects the sole candidate.
        self._refresh_volume()

    @Slot()
    def _finished(self):
        worker = self._worker
        if worker is None or self.sender() is not worker:
            return
        worker.wait()
        self._worker = None
        try:
            if isinstance(worker, CarvingWorker):
                self._apply_carving_result(worker)
            elif isinstance(worker, RecoveryWorker):
                self._apply_recovery_result(worker)
            elif isinstance(worker, DirectoryWorker):
                self._apply_directory_result(worker)
            else:
                self._apply_hash_result(worker)
        finally:
            self.cases.finished(worker)
            worker.deleteLater()
            if isinstance(worker, DirectoryWorker) and self._integrity != "Match":
                self._latest_run = None
            if (isinstance(worker, (RecoveryWorker, DirectoryWorker))
                    and self._integrity != "Match"):
                self.carving_view.reset()
            elif (isinstance(worker, HashWorker) and self._integrity == "Match"):
                self.carving_view.reset("Select formats and scan the whole image, including unallocated space.")
            self._buttons()
            if self._closing and not self.cases.job:
                self.close()
            elif self.hasFocus():
                (self.verify_button if self.baseline else self.open_button).setFocus()

    def _apply_hash_result(self, worker):
        result = worker.result
        if self.cases.case and self.baseline is None and (worker.cancelled.is_set() or result is None):
            self.cases.notice("Image not registered · Open a readable image to continue.")
        # A click may have arrived after the last chunk but before this queued slot.
        if worker.cancelled.is_set():
            self.partition_view.clear("Cancelled")
            self.volume_view.set_state("Verification required", "The read was cancelled.")
            self._status("Cancelled", "The read was cancelled. No new digest was recorded.")
        elif result is None:
            self.partition_view.clear("Not verified")
            self.volume_view.set_state("Verification required", "The image was not verified.")
            self._status("Not verified", worker.error or "The image could not be read.")
        elif self.baseline is None:
            self.baseline = result
            self.cases.register()
            self._baseline_ranges = _candidate_ranges(worker.mbr)
            self.volume_view.set_state("Verification required",
                                       "Select Verify Again to capture the volume boot sector.")
            self.baseline_field.setText(result.sha256)
            self.baseline_field.setToolTip(f"Recorded at {result.timestamp}")
            self.partition_view.display(result, worker.mbr, verified=False)
            self._status("Baseline recorded", "Select Verify Again to compare a second read with this baseline.", result.timestamp)
        else:
            self.current_field.setText(result.sha256)
            if self.baseline.size == result.size and self.baseline.sha256 == result.sha256:
                self._accept_verified(result, worker.mbr)
                self._status("Match", "Both reads returned the same byte count and SHA-256 digest.", result.timestamp)
            else:
                self.partition_view.clear("Mismatch")
                self.volume_view.set_state("Verification required", "The image differs from the baseline.")
                self._status("Mismatch", "The image differs from the baseline. The original baseline is unchanged.", result.timestamp)

    def closeEvent(self, event):
        if self._export_dialog:
            event.ignore()
            self._closing = True
            self._export_dialog.reject()
            return
        if self.cases.history:
            self.cases.history.reject()
        if self._worker is not None or self.cases.job:
            event.ignore()
            self._closing = True
            self.cancel_read()
            return
        if not self.cases.allow_loss():
            self._closing = False
            self._buttons()
            event.ignore()
            return
        self._closing = False
        if self.cases.case:
            self.cases.switch(None, None)
        self._buttons()
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
