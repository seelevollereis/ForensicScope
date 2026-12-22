"""File Carving tab. All row details are served from the in-memory run record."""

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QPushButton, QSizePolicy, QSpinBox, QSplitter, QTableView, QVBoxLayout, QWidget,
)

if __package__:
    from .carving_checks import MIB, SIGNATURES, Limits
    from .jpeg_validator import jpeg_available
    from .png_fragments import FragmentOptions
else:
    from carving_checks import MIB, SIGNATURES, Limits
    from jpeg_validator import jpeg_available
    from png_fragments import FragmentOptions


class _Results(QAbstractTableModel):
    headers = ("Format", "Start", "End (excl.)", "Bytes", "Check", "Output")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows, self.saved = [], {}

    def display(self, report):
        self.beginResetModel()
        self.rows = report["candidates"] if report else []
        self.saved = {f["candidate_id"]: f for f in report["outputs"]} if report else {}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headers[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return r["reason"] or r["status"]
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() in (1, 2, 3):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.DisplayRole:
            v = (r["format"], r["start"], r["end"], r["length"], r["status"],
                 "Saved" if r["id"] in self.saved else "Not saved")[index.column()]
            return str(v) if v is not None else ""


class CarvingView(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(6)
        tools = QHBoxLayout()
        self.checks = {}
        self.jpeg = jpeg_available()
        for fmt in SIGNATURES:
            check = QCheckBox(fmt)
            enabled = self.jpeg or fmt != "JPEG"
            check.setChecked(enabled)
            check.setEnabled(enabled)
            if not enabled:
                check.setText("JPEG (plugin unavailable)")
            check.toggled.connect(lambda checked: self.changed.emit())
            tools.addWidget(check)
            self.checks[fmt] = check
        tools.addSpacing(12)
        self.limit = QSpinBox()
        self.limit.setRange(1, 64)
        self.limit.setValue(16)
        self.limit.setSuffix(" MiB")
        self.limit.setAccessibleName("Maximum bytes per candidate in MiB")
        tools.addWidget(QLabel("Per file"))
        tools.addWidget(self.limit)
        self.fragment_options = FragmentOptions()
        self.fragments = QCheckBox("Try two-fragment PNG")
        self.fragments.setToolTip("Check continuous PNGs first. Stop at the first exact join per header.")
        self.fragments.toggled.connect(lambda checked: self.changed.emit())
        tools.addSpacing(10)
        tools.addWidget(self.fragments)
        cfg = self.fragment_options
        self.geometry_label = QLabel(f"{cfg.block} B  ·  {cfg.max_blocks} blocks/part")
        tools.addWidget(self.geometry_label)
        tools.addStretch()
        self.scope = QLabel("Whole image")
        tools.addWidget(self.scope)
        self.scan_button = QPushButton("Scan Image")
        self.scan_button.setMinimumSize(112, 30)
        tools.addWidget(self.scan_button)
        layout.addLayout(tools)
        self.summary = QLabel()
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        font = self.summary.font()
        font.setBold(True)
        self.summary.setFont(font)
        summary_layout = QHBoxLayout()
        summary_layout.addWidget(self.summary, 1)
        self.trial = QSpinBox()
        self.trial.setAccessibleName("Inspect PNG join for the selected header")
        self.trial.setPrefix("Inspect join   ")
        self.trial.setKeyboardTracking(False)
        self.trial.valueChanged.connect(self._details)
        summary_layout.addWidget(self.trial)
        layout.addLayout(summary_layout)
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.table = QTableView()
        self.model = _Results(self.table)
        self.table.setModel(self.model)
        self.table.setAccessibleName("Carving candidates")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        hdr = self.table.horizontalHeader()
        for i, value in enumerate(("Format", "20976640", "20976640", "67108864",
                                   "Structure checked", "Not saved")):
            hdr.resizeSection(i, hdr.fontMetrics().horizontalAdvance(value) + 22)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.details = QPlainTextEdit()
        self.details.setAccessibleName("Selected candidate and run details")
        self.details.setReadOnly(True)
        self.details.setMinimumWidth(205)
        self.split.addWidget(self.table)
        self.split.addWidget(self.details)
        self.split.setSizes([650, 310])
        layout.addWidget(self.split, 1)
        self.table.selectionModel().selectionChanged.connect(self._selection)
        self.reset()

    def options(self):
        formats = tuple(k for k, v in self.checks.items() if v.isChecked() and (k != "JPEG" or self.jpeg))
        enabled = self.fragments.isChecked() and "PNG" in formats
        return (formats, Limits(length=self.limit.value() * MIB), self.fragment_options if enabled else None)

    def controls(self, idle, verified, size):
        for fmt, check in self.checks.items():
            check.setEnabled(idle and (self.jpeg or fmt != "JPEG"))
        self.limit.setEnabled(idle)
        png_selected = self.checks["PNG"].isChecked()
        if not png_selected:
            self.fragments.setChecked(False)
        self.fragments.setEnabled(idle and png_selected)
        self.geometry_label.setEnabled(self.fragments.isChecked())
        self.scan_button.setEnabled(idle and verified and bool(self.options()[0]))
        self.scope.setText(f"Whole image   [0, {size})" if size else "Whole image")

    def reset(self, message="Verify the image to enable a whole-image scan."):
        self.report, self.folder, self.warning = None, None, ""
        self.trial.hide()
        self.model.display(None)
        self.summary.setText(message)
        self.details.setPlainText("Select a row to inspect its boundaries and source. "
                                  "Two-fragment search is optional for PNG.")

    def checking(self, count):
        self.summary.setText(f"Checking PNG joins    ·    Attempts  {count}")

    def display(self, report, folder, warning):
        self.report, self.folder, self.warning = report, folder, warning
        self.model.display(report)
        msg = (f"{report['status']}    ·    Signature hits  {report['hit_count']}    ·    "
               f"Passed  {report['passed_count']}    ·    Saved  {report['output_count']}")
        if report["png_hints"] and report["png_hints"]["clipped"]:
            msg += "    ·    PNG hints clipped"
        if "fragments" in report:
            msg += f"    ·    PNG joins  {report['fragments']['trial_count']}"
        if warning:
            msg += "    ·    Record not saved"
        self.summary.setText(msg)
        self.summary.setToolTip(msg)
        if self.model.rows:
            self.table.selectRow(0)
        self._selection()

    def _selection(self):
        selected = self.table.selectionModel().selectedRows()
        row = self.model.rows[selected[0].row()] if selected and selected[0].row() < len(self.model.rows) else {}
        n = len(row.get("trials", []))
        self.trial.setVisible(n > 0)
        if n:
            self.trial.blockSignals(True)
            self.trial.setRange(1, n)
            self.trial.setSuffix(f"  of  {n}")
            self.trial.setValue(row.get("accepted_trial") or 1)
            self.trial.blockSignals(False)
        self._details()

    def _details(self):
        r = self.report
        if not r:
            return
        lines = []
        if r["reason"]:
            lines.append(f"{r['failure_stage']}  ·  {r['reason']}")
        if self.warning:
            lines.append(self.warning)
        selected = self.table.selectionModel().selectedRows()
        if selected and selected[0].row() < len(self.model.rows):
            row = self.model.rows[selected[0].row()]
            lines.append(f"{row['format']}  ·  {row['status']}")
            if row.get("trials"):
                lines.extend(_join_lines(row, self.trial.value()))
            elif row.get("fragment_status"):
                lines.append(f"Fragment search   {row['fragment_status']}")
            if row["reason"] and not row.get("trials"):
                lines.append(row["reason"])
            lines.append(f"Signature hit at {row['start']}   ·   {row['signature']}")
            if row["end"] is not None and not row.get("source_ranges"):
                lines.append(f"Source   [{row['start']}, {row['end']})")
            if row["overlaps"]:
                lines.append(f"Overlaps candidate IDs   {row['overlaps']}")
            output = self.model.saved.get(row["id"])
            if output:
                lines.extend([output["name"], "SHA-256", output["sha256"]])
            check = row.get("contiguous_check", row)
            if row.get("trials"):
                lines.extend(["", f"Continuous check   {check['status']}", check["reason"] or ""])
            lines.append(f"Stage   {check['stage']}")
            if check.get("error_offset") is not None:
                lines.append(f"Failure offset   {check['error_offset']}")
            for key, value in check.get("details", {}).items():
                lines.append(f"{key.replace('_', ' ').capitalize()}   {value}")
        elif not r["hit_count"]:
            lines.append("No signatures recorded.")
        lines.extend(["", "Original comparison   Not performed",
                      f"Searched   {r['bytes_searched']} bytes", f"Read   {r['image']['bytes_read']} bytes"])
        if self.folder:
            lines.extend(["Run directory", str(self.folder)])
        self.details.setPlainText("\n".join(lines))


def _join_lines(row, number):
    attempt = row["trials"][number - 1]
    lines = []
    if row.get("accepted_trial"):
        lines.extend([f"First valid join {row['accepted_trial']}",
                      _ranges(row["source_ranges"]), row["ambiguity"]])
    else:
        lines.append(f"Fragment search   {row['fragment_status']}")
    lines.extend(["", f"Join {number}   ·   {attempt['status']}   ·   {attempt['stage']}",
                  _ranges(attempt["source_ranges"]), f"Joined bytes   {attempt['length']}"])
    if attempt.get("reason"):
        lines.append(attempt["reason"])
    details = attempt.get("details", {})
    if "crc_source_ranges" in details:
        lines.extend([f"{details['chunk']} CRC   stored {details['stored_crc']}   computed {details['computed_crc']}",
                      f"CRC in file   {_ranges([details['logical_crc_range']])}",
                      f"CRC in image   {_ranges(details['crc_source_ranges'])}"])
    elif attempt.get("physical_error_offset") is not None:
        lines.append(f"Image error offset   {attempt['physical_error_offset']}")
    elif attempt.get("exclusive_end") is not None:
        lines.append(f"End of attempted source   {attempt['exclusive_end']} (exclusive)")
    lines.append("")
    return lines


def _ranges(ranges):
    return "  +  ".join(f"[{a}, {b})  ({b-a} B)" for a, b in ranges)
