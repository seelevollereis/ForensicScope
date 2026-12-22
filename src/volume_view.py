"""Read-only presentation of a verified VBR and its derived FAT32 regions."""

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel,
    QPlainTextEdit, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)


class _CopyTable(QTableWidget):
    """Copy selected cells as rows of tab-separated text."""

    def __init__(self, name, columns, numeric_columns):
        super().__init__(0, len(columns))
        self.setAccessibleName(name)
        self.setHorizontalHeaderLabels(columns)
        self.numeric_columns = numeric_columns
        for col in numeric_columns:
            self.horizontalHeaderItem(col).setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)
        self.horizontalHeader().setStretchLastSection(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ContiguousSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def populate(self, rows):
        self.setRowCount(0)
        self.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for col, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if col in self.numeric_columns:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.setItem(row, col, cell)
        self.horizontalHeader().setStretchLastSection(False)
        self.resizeColumnsToContents()
        for col in range(self.columnCount()):
            self.setColumnWidth(col, self.columnWidth(col) + 8)
        self.horizontalHeader().setStretchLastSection(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        item = self.currentItem()
        if item is not None and item.isSelected():
            self.scrollToItem(item)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy) and self.selectedRanges():
            selection = self.selectedRanges()[0]
            lines = []
            for row in range(selection.topRow(), selection.bottomRow() + 1):
                cells = (self.item(row, col).text()
                         for col in range(selection.leftColumn(), selection.rightColumn() + 1))
                lines.append("\t".join(cells))
            QApplication.clipboard().setText("\n".join(lines))
            return
        super().keyPressEvent(event)


def _region_rows(layout):
    regions = [("Reserved", layout.source.start, layout.fat_ranges[0][0])]
    for index, (start, end) in enumerate(layout.fat_ranges, 1):
        regions.append((f"FAT {index}", start, end))
    regions.append(("Data clusters", layout.data_start, layout.data_end))
    regions.append((f"Root cluster {layout.root_cluster}", *layout.root_range))
    if layout.data_end < layout.volume_end:
        regions.append(("Partial cluster", layout.data_end, layout.volume_end))
    if layout.volume_end < layout.source.end:
        regions.append(("Outside volume", layout.volume_end, layout.source.end))
    return [(name, f"{lo:,}", f"{hi:,}", f"{hi - lo:,}") for name, lo, hi in regions]


def _field_row(field):
    if field.name in ("BPB_ExtFlags", "BPB_FSVer", "Signature"):
        value = f"0x{field.value:04X}"
    elif isinstance(field.value, int):
        value = f"{field.value:,}"
    else:
        value = field.value
    return field.name, str(field.offset), field.raw.hex(" ").upper(), value


class VolumeView(QWidget):
    def __init__(self):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(6)
        header = QHBoxLayout()
        self.status = QLabel()
        font = self.status.font()
        font.setBold(True)
        self.status.setFont(font)
        self.source_label = QLabel()
        self.source_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        header.addWidget(self.status)
        header.addStretch()
        header.addWidget(self.source_label)
        outer.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.fields = _CopyTable("Boot sector fields", ("Field", "Offset", "Raw bytes (hex)", "Value"),
                                 (1, 3))
        self.regions = _CopyTable("Image byte ranges", ("Region", "Start (B)", "End excl. (B)", "Size (B)"),
                                  (1, 2, 3))
        self.fields.horizontalHeaderItem(1).setToolTip("Byte offset relative to the VBR")
        self.regions.horizontalHeaderItem(2).setToolTip("The end byte is excluded")
        self.message = QPlainTextEdit()
        self.message.setAccessibleName("Volume diagnostics")
        self.message.setReadOnly(True)
        self.message.setTabChangesFocus(True)
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.message.setFrameShape(QFrame.Shape.NoFrame)
        self.message.viewport().setAutoFillBackground(False)
        for widget in (self.fields, self.regions, self.message):
            body.addWidget(widget, 1)
        outer.addLayout(body, 1)

        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary.setWordWrap(True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        outer.addWidget(self.summary)
        self.set_state("Verification required", "Open an image and select Verify Again.")

    @property
    def current_layout(self):
        return self.result.layout if self.result else None

    def set_state(self, status, message="", source=None):
        self.result = None
        self.status.setText(status)
        self.source_label.setText(
            f"Slot {source.slot}   ·   Partition [{source.start}, {source.end}) B" if source else ""
        )
        for table in (self.fields, self.regions):
            table.setRowCount(0)
            table.hide()
        self.summary.clear()
        self.summary.hide()
        self.message.setPlainText(message)
        self.message.show()

    def display(self, source, result):
        self.set_state(result.status, "\n".join(result.diagnostics), source)
        self.result = result
        if result.fields:
            self.fields.populate([_field_row(field) for field in result.fields])
            self.fields.show()
            if result.rejected_field:
                row = result.fields.index(result.rejected_field)
                # A modifier held while the worker finishes must not toggle off the diagnostic.
                flags = QItemSelectionModel.SelectionFlag
                self.fields.setCurrentCell(row, 0, flags.ClearAndSelect | flags.Rows)
                self.fields.scrollToItem(self.fields.item(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        layout = result.layout
        if layout is None:
            return
        self.regions.populate(_region_rows(layout))
        self.regions.show()
        self.message.hide()
        mode = "FAT mirroring enabled" if layout.active_fat is None else f"Active FAT {layout.active_fat + 1}"
        note = (f"{layout.cluster_count:,} clusters   ·   {layout.cluster_size:,} B per cluster"
                f"   ·   {mode}   ·   Root range covers the first cluster only.")
        if result.diagnostics:
            note += "\nWarnings: " + " ".join(result.diagnostics)
        self.summary.setText(note)
        self.summary.show()
