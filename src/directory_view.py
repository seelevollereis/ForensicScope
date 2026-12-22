"""Read-only root directory table and the source evidence for its selected row."""

from PySide6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QPlainTextEdit, QPushButton, QSizePolicy, QSplitter, QTableView, QVBoxLayout, QWidget,
)


class DirectoryModel(QAbstractTableModel):
    columns = ("Entry index", "Offset (B)", "Type", "State", "Short name", "First cluster", "Size (B)")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        col = index.column()
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (0, 1, 5, 6):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.DisplayRole:
            e = self.rows[index.row()]
            return (str(e.index), f"{e.offset:,}", e.kind, e.state, e.name,
                    f"{e.first_cluster:,}", f"{e.size:,}")[col]
        return None


class _DirectoryTable(QTableView):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        current = self.currentIndex()
        if current.isValid() and self.selectionModel().isSelected(current):
            self.scrollTo(current)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            model = self.model()
            rows = sorted(index.row() for index in self.selectionModel().selectedRows())
            if rows:
                text = "\n".join("\t".join(model.index(row, col).data()
                                           for col in range(model.columnCount())) for row in rows)
                QApplication.clipboard().setText(text)
            return
        super().keyPressEvent(event)


def _describe(e):
    flags = ("Read only", "Hidden", "System", "Volume label", "Directory", "Archive")
    attributes = ", ".join(name for bit, name in enumerate(flags) if e.attributes & (1 << bit))
    lo, hi = e.byte_range
    lines = [
        f"Entry {e.index}   ·   Directory cluster {e.cluster:,}   ·   Source [{lo}, {hi}) B"
        f"   ·   Attributes 0x{e.attributes:02X} {attributes}",
        f"Raw bytes   {e.raw.hex(' ').upper()}",
    ]
    if e.first_range:
        start, end = e.first_range
        lines.append(f"First cluster {e.first_cluster:,}   ·   [{start}, {end}) B"
                     f"   ·   Declared length {e.size:,} B")
    if e.first_byte_unknown:
        lines.append("E5 marks a released entry. The first name byte is unknown.")
    if e.candidate:
        lines[-1] += " This slot alone cannot establish file integrity."
    if e.kind != "Volume label":
        lines.append(f"Created {e.created}   ·   Written {e.modified}   ·   Last access {e.accessed}"
                     "   ·   Time zone unknown")
        if e.raw[13]:
            lines.append(f"Creation subsecond byte {e.raw[13]}")
    lines.extend(e.exclusions)
    lines.extend(e.warnings)
    return "\n".join(lines)


class DirectoryView(QWidget):
    def __init__(self):
        super().__init__()
        self.result = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 8, 14, 8)
        outer.setSpacing(5)

        top = QHBoxLayout()
        self.status = QLabel()
        font = self.status.font()
        font.setBold(True)
        self.status.setFont(font)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary.setWordWrap(True)
        self.read_button = QPushButton("Read Root Directory")
        self.read_button.setMinimumSize(self.read_button.sizeHint().width() + 18, 30)
        self.read_button.setToolTip("Open the image once and recheck SHA-256 before listing entries.")
        top.addWidget(self.status)
        top.addSpacing(8)
        top.addWidget(self.summary, 1)
        top.addWidget(self.read_button)
        self.recover_button = QPushButton("Recover Selected")
        self.recover_button.setMinimumSize(self.recover_button.sizeHint().width() + 18, 30)
        self.recover_button.setToolTip("Select one deleted file and choose a separate results folder.")
        self.recover_button.setEnabled(False)
        top.addWidget(self.recover_button)
        outer.addLayout(top)

        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.table = _DirectoryTable()
        self.table.setAccessibleName("Root directory entries")
        self.model = DirectoryModel(self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ContiguousSelection)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(80)
        # Keep the header, one data row and a horizontal scrollbar usable when resized.
        self.table.setMinimumHeight(header.sizeHint().height() + 24
                                    + self.table.horizontalScrollBar().sizeHint().height() + 6)
        for col, width in enumerate((86, 115, 105, 165, 155, 104, 104)):
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.selectionModel().selectionChanged.connect(self._selection)
        split.addWidget(self.table)

        self.details = QPlainTextEdit()
        self.details.setAccessibleName("Directory record and diagnostics")
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(self.details.fontMetrics().lineSpacing() * 2 + 10)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.viewport().setAutoFillBackground(False)
        self.details.setTabChangesFocus(True)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        split.addWidget(self.details)
        split.setSizes([112, 98])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        outer.addWidget(split, 1)
        self.reset()

    def clear(self, status, message="", summary=""):
        self.result = None
        self.recovery = None
        self._recovered_entry = None
        self.recover_button.setEnabled(False)
        self.status.setText(status)
        self.summary.setText(summary)
        self.model.replace(())
        self.table.hide()
        self.details.setPlainText(message)

    def reset(self, layout=None):
        self.read_button.setEnabled(layout is not None)
        if layout is None:
            self.clear("Valid FAT32 layout required",
                       "Verify the image and select a FAT32 partition with a valid volume layout.")
        else:
            self.clear("Ready to read", "Reading the root directory verifies the full image again.",
                       f"Slot {layout.source.slot}   ·   Root cluster {layout.root_cluster:,}")

    def display(self, result):
        self.result = result
        chain = result.chain
        self.status.setText("Directory read" if result.records or result.lfn_slots else "Empty directory")
        self.summary.setText(
            f"Slot {result.source.slot}   ·   Root {chain.numbers[0]:,}   ·   Clusters {len(chain.numbers):,}"
            f"   ·   Records {len(result.records):,}   ·   LFN skipped {len(result.lfn_slots):,}"
            f"   ·   Candidates {result.candidate_count:,}   ·   {result.stop_reason}")
        self._directory_summary = self.summary.text()
        self.model.replace(result.records)
        self.table.setVisible(bool(result.records))
        if result.records:
            first = next((i for i, item in enumerate(result.records) if item.candidate), 0)
            index = self.model.index(first, 0)
            flags = QItemSelectionModel.SelectionFlag
            self.table.selectionModel().setCurrentIndex(index, flags.ClearAndSelect | flags.Rows)
            self.table.scrollTo(index)
        else:
            self.details.setPlainText("No short directory entries precede the end of this directory.")

    def selected_entry(self):
        rows = self.table.selectionModel().selectedRows()
        if self.result is None or len(rows) != 1 or not rows[0].isValid():
            return None
        return self.result.records[rows[0].row()]

    def _selection(self):
        entry = self.selected_entry()
        if self.recovery and entry is self._recovered_entry:
            self._show_result()
            return
        if self.result:
            self.status.setText("Directory read" if self.result.records else "Empty directory")
            self.summary.setText(self._directory_summary)
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self.details.setPlainText(_describe(self.model.rows[rows[0].row()]))
        else:
            self.details.clear()

    def begin_recovery(self):
        self.recovery = None
        self._recovered_entry = None
        self.status.setText("Recovering")
        self.summary.setText("Checking this candidate against the verified image")
        self.details.setPlainText("Preparing the output folder")

    def show_recovery(self, report, folder, warning):
        self.recovery = report
        self._recovered_entry = self.selected_entry()
        self._folder = folder
        self._warning = warning
        self._show_result()

    def _show_result(self):
        r = self.recovery
        output = r["outputs"]
        status = "Extracted (assumed contiguous)" if output else r["status"]
        self.status.setText(status)
        self.summary.setText(f"Slot {r['volume']['slot']}   ·   Entry {r['entry']['index']}"
                             f"   ·   First character unknown")
        lines = []
        if r["reason"]:
            lines.append(f"{r['failure_stage']}   ·   {r['reason']}")
        if self._warning:
            lines.append(self._warning)
        if r["planned_range"]:
            a, b = r["planned_range"]
            label = "Source" if output else "Planned"
            lines.append(f"{label}   [{a}, {b}) B   ·   {b-a:,} bytes   ·   "
                         f"Clusters {r['first_cluster']}–{r['last_cluster']}")
        if r["fat_checks"]:
            lines.append("     ".join(f"FAT {c['fat']}   {c['free']}/{c['checked']} checked entries free"
                                      for c in r["fat_checks"]))
        if output:
            lines.append(f"SHA-256   {output[0]['sha256']}")
        lines.append(f"Files extracted   {len(output)}   ·   Original comparison   {r['original_comparison']}"
                     f"   ·   Image check   {r['image']['verification']}")
        if self._folder:
            name = output[0]["name"] if output else "run.json"
            lines.append(f"{'Saved' if output else 'Record'}   {self._folder / name}")
        if self._recovered_entry is not None:
            lines.extend(("", _describe(self._recovered_entry)))
        self.details.setPlainText("\n".join(lines))
