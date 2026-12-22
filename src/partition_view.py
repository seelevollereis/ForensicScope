"""Read-only MBR view. A highlighted row is not necessarily a usable partition."""

from PySide6.QtCore import QSignalBlocker, Qt, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

if __package__:
    from .mbr import SECTOR_SIZE, VerifiedPartition
else:
    from mbr import SECTOR_SIZE, VerifiedPartition


class PartitionView(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 8)
        layout.setSpacing(6)
        summary = QHBoxLayout()
        self.status = QLabel()
        font = self.status.font()
        font.setBold(True)
        self.status.setFont(font)
        self.snapshot = QLabel()
        summary.addWidget(self.status)
        summary.addSpacing(10)
        summary.addWidget(self.snapshot)
        summary.addStretch()
        summary.addWidget(QLabel(f"Sector size assumed: {SECTOR_SIZE} B"))
        layout.addLayout(summary)

        columns = ("Slot", "Partition Type", "Start LBA", "Total Sectors",
                   "Partition Offset (B)", "Partition Size (B)")
        table = self.table = QTableWidget(0, len(columns))
        table.setAccessibleName("MBR partition records")
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        header = table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(True)
        for col, width in enumerate((60, 210, 125, 130, 185, 170)):
            table.setColumnWidth(col, width)
        table.setMinimumHeight(header.sizeHint().height() + table.verticalHeader().defaultSectionSize() + 22)
        table.itemSelectionChanged.connect(self._describe)
        layout.addWidget(table, 1)

        self.details = QPlainTextEdit()
        self.details.setAccessibleName("Source range and diagnostics")
        self.details.setReadOnly(True)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.viewport().setAutoFillBackground(False)
        self.details.setFixedHeight(self.details.fontMetrics().lineSpacing() * 2 + 14)
        self.details.setTabChangesFocus(True)
        layout.addWidget(self.details)
        self.clear("No image")

    def clear(self, status):
        self.report = None
        self.source = None
        self._verified = False
        self._rows = []
        self.status.setText(status)
        self.snapshot.clear()
        with QSignalBlocker(self.table):
            self.table.setRowCount(0)
        self.details.clear()

    def display(self, baseline, report, *, verified):
        self.clear(report.status)
        self.report = report
        self.source = (baseline.sha256, baseline.size)
        self._verified = verified
        self.snapshot.setText("Image hash matches baseline" if verified else "Baseline snapshot")
        self._rows = [entry for entry in report.entries if entry.type_code]
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self._rows))
            for row, entry in enumerate(self._rows):
                candidate = entry.slot in report.candidate_slots
                name = f"0x{entry.type_code:02X}"
                if candidate:
                    name += " · FAT32 candidate"
                values = (str(entry.slot), name, f"{entry.start_lba:,}",
                          f"{entry.sectors:,}", f"{entry.start:,}", f"{entry.length:,}")
                tip = (f"Slot {entry.slot} at byte {entry.offset}\n"
                       f"{entry.raw.hex(' ').upper()}\nBoot flag 0x{entry.boot:02X}")
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(tip)
                    self.table.setItem(row, col, item)
                if candidate and len(report.candidate_slots) == 1:
                    self.table.selectRow(row)
        self._describe()

    def _selected_entry(self):
        rows = self.table.selectionModel().selectedRows()
        return self._rows[rows[0].row()] if rows else None

    @property
    def selected_slot(self):
        entry = self._selected_entry()
        if entry and entry.slot in self.report.candidate_slots:
            return entry.slot
        return None

    @property
    def verified(self):
        return self._verified

    @property
    def verified_partition(self):
        """Return a source-bound extent only after a match and a valid choice."""
        if not self._verified or self.selected_slot is None:
            return None
        entry = self._selected_entry()
        return VerifiedPartition(*self.source, entry.slot, entry.start, entry.end)

    @Slot()
    def _describe(self):
        if self.report is None:
            return
        lines = []
        entry = self._selected_entry()
        if entry is None and len(self._rows) == 1:
            entry = self._rows[0]
        if entry:
            lines.append(
                f"Slot {entry.slot}   ·   MBR entry [{entry.offset}, {entry.offset + 16}) B"
                f"   ·   Partition {entry.byte_range} B   ·   Boot flag 0x{entry.boot:02X}"
            )
        lines.extend(self.report.diagnostics)
        if self.report.candidate_slots and self.selected_slot is None:
            lines.append("Select a FAT32 candidate to inspect its source range.")
        elif self.selected_slot is not None:
            if self._verified:
                lines.append("See Volume Information for the BPB validation result.")
            else:
                lines.append("Select Verify Again to check the volume parameters.")
        self.details.setPlainText("\n".join(lines))
