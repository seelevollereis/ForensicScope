"""Case entry and run history. Database work is dispatched by the session."""
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout)

if __package__:
    from .case_store import fields
    from .carving_view import _join_lines
else:
    from case_store import fields
    from carving_view import _join_lines


def plain(value=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(value)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


def heading(text):
    label = plain(text)
    font = label.font()
    font.setBold(True)
    font.setPointSize(14)
    label.setFont(font)
    return label


class NewCase(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("New Case")
        self.resize(535, 350)
        layout = QVBoxLayout(self)
        layout.addWidget(heading("Create a local case"))
        layout.addWidget(plain("The case reference and analyst are saved with the case and are read-only afterwards."))
        form = QFormLayout()
        layout.addLayout(form)
        self.reference = QLineEdit()
        self.analyst = QLineEdit()
        self.description = QPlainTextEdit()
        self.description.setMaximumHeight(95)
        self.location = QLineEdit()
        self.location.setReadOnly(True)
        self.location.setPlaceholderText("Choose a parent folder outside evidence")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        row = QHBoxLayout()
        row.addWidget(self.location)
        row.addWidget(browse)
        form.addRow("Case reference", self.reference)
        form.addRow("Analyst", self.analyst)
        form.addRow("Description (optional)", self.description)
        form.addRow("Parent folder", row)
        self.preview_id = uuid4().hex
        self.preview = QLineEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("Choose a parent folder to preview the full path")
        self.location.textChanged.connect(self.preview_location)
        form.addRow("Case folder", self.preview)
        self.message = plain("A new case_<id> folder will contain the database, runs and exports.")
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def preview_location(self, parent):
        path = str(Path(parent)/("case_"+self.preview_id)) if parent else ""
        self.preview.setText(path)
        self.preview.setToolTip(path)

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "Select a case parent folder")
        if path:
            self.location.setText(path)
            self.location.setToolTip(path)

    def accept(self):
        try:
            self.values = fields(self.reference.text(), self.analyst.text(), self.description.toPlainText())
            if not self.location.text():
                raise ValueError("Choose a parent folder.")
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        super().accept()


def describe(case, a, digest):
    r = a.record
    image = r["image"]
    lines = [f"Run  {r['run_id']}", a.method, f"{r['started_utc']}  to  {r['ended_utc']}",
             f"Case ID  {case.id}", f"Image ID  {a.binding['image_id']}", str(a.image_path),
             f"Verification  {image['verification']}     Run status  {r['status']}     Files  {r['output_count']}",
             f"Baseline  {image['size']:,} bytes   {image['baseline_utc']}", image["baseline_sha256"],
             f"Read  {image['bytes_read']:,} bytes   {image['verified_utc'] or 'Not verified'}",
             image["sha256"] or "No stable digest"]
    if r["failure_stage"] or r["reason"]:
        lines.append(f"{r['failure_stage'] or ''}  {r['reason'] or ''}")
    lines.extend(["", "Saved run" if a.folder else "Memory only · original manifest not published",
                  str(a.folder) if a.folder else "Viewing the database copy.",
                  "External files have not been rechecked.", a.warning or ""])
    if "entry" in r:
        lines += [f"Directory entry  {r['entry']['short_name']}  {span(r['entry']['range'])}",
                  f"Planned  {span(r['planned_range'])}   {r['assumption']}"]
        for fat in r["fat_checks"] or []:
            lines.append(f"FAT {fat['fat']}   {fat['free']}/{fat['checked']} free   {span(fat['range'])}")
            if fat.get("first_nonzero"):
                z = fat["first_nonzero"]
                lines.append(f"Occupied cluster {z['cluster']} at {z['offset']}  {z['raw']}")
    else:
        lines += [f"Signature hits  {r['hit_count']}    Passed  {r['passed_count']}",
                  f"Candidate results  {r['by_status']}"]
        if "fragments" in r:
            f = r["fragments"]
            lines.append(f"Join attempts  {f['trial_count']}   Rejected by stage  {f['rejected_by_stage']}")
        for row in r["candidates"]:
            if row.get("reason"):
                lines.append(f"Candidate {row['id']}  {row['reason']}")
    for n, o in enumerate(r["outputs"], 1):
        parts = o["source_ranges"] if "source_ranges" in o else [o["source_range"]]
        key = o.get("candidate_id") or f"s{r['volume']['slot']}-e{r['entry']['range'][0]}"
        lines += ["", f"File {n}   Candidate {key}   {o['name']}    {o['size']:,} bytes",
                  " + ".join(map(span, parts)), o["sha256"]]
    lines += ["", "Database record SHA-256", digest]
    return "\n".join(lines)


def span(pair):
    return "[%s, %s)" % tuple(pair) if pair else "Not recorded"


class History(QDialog):
    def __init__(self, session):
        super().__init__(session.w)
        self.session = session
        self.case = session.case
        self.epoch = session.epoch
        self.page_number = 0
        self.has_more = False
        self.rows = []
        self.ticket = self.analysis = None
        self.setWindowTitle("Run History")
        self.setWindowModality(Qt.WindowModal)
        self.resize(976, 668)
        layout = QVBoxLayout(self)
        layout.addWidget(heading("Run history"))
        info = self.case.info
        about = QPlainTextEdit()
        about.setReadOnly(True)
        about.setMaximumHeight(84)
        about.setPlainText(f"{info['reference']}    ·    Analyst  {info['analyst']}\n"
                           f"{self.case.root}\n{info['description'] or 'No description'}")
        layout.addWidget(about)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.image, self.method, self.status = QComboBox(), QComboBox(), QComboBox()
        for cb, name in zip((self.image,self.method,self.status), ("All images","All methods","All states")):
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(15)
            cb.addItem(name, None)
            filters.addWidget(cb,1)
        for name in ("Extracted","Completed","Rejected","Failed","Cancelled","Incomplete","Unresolved"):
            self.status.addItem(name,name)
        self.back, self.next = QPushButton("Previous"), QPushButton("Next")
        self.page_label = plain("Page 1")
        for x in (self.back,self.page_label,self.next):
            filters.addWidget(x)
        self.back.clicked.connect(lambda:self.refresh(self.page_number-1))
        self.next.clicked.connect(lambda:self.refresh(self.page_number+1))
        split = QSplitter(Qt.Vertical)
        layout.addWidget(split,1)
        self.table = QTableWidget(0,7)
        self.table.setHorizontalHeaderLabels(["Started (UTC)","Image","Method","Verification","Run status","Files","Run ID"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        for i,n in enumerate((173,152,115,115,113,48,124)):
            self.table.setColumnWidth(i,n)
        self.table.horizontalHeader().setStretchLastSection(True)
        split.addWidget(self.table)
        self.inspector = QHBoxLayout()
        self.candidate, self.trial = QComboBox(), QSpinBox()
        self.trial.setKeyboardTracking(False)
        self.trial.setPrefix("Inspect join   ")
        self.candidate.currentIndexChanged.connect(self.pick_candidate)
        self.trial.valueChanged.connect(self.show_join)
        for widget in (self.candidate, self.trial):
            widget.hide()
            self.inspector.addWidget(widget)
        self.inspector.addStretch()
        self.joins = {}
        layout.addLayout(self.inspector)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        split.addWidget(self.details)
        split.setSizes([154,272])
        self.table.itemSelectionChanged.connect(self.select)
        actions = QHBoxLayout()
        self.notice = plain("Loading summaries…")
        self.export = QPushButton("Export Selected Run")
        self.export.clicked.connect(lambda:self.session.export_history(self))
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        actions.addWidget(self.notice,1)
        actions.addWidget(self.export)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.busy(True)

    def set_joins(self, rows):
        self.joins = {r["id"]:r for r in rows if r.get("trials")}
        self.candidate.blockSignals(True)
        self.candidate.clear()
        for key in self.joins:
            self.candidate.addItem(f"Candidate {key}", key)
        self.candidate.blockSignals(False)
        for widget in (self.candidate, self.trial):
            widget.setVisible(bool(self.joins))
        if self.joins:
            self.pick_candidate()

    def join_selection(self):
        if self.joins:
            return self.candidate.currentData(), self.trial.value()
        return None

    def pick_candidate(self):
        row = self.joins[self.candidate.currentData()]
        n = len(row["trials"])
        self.trial.blockSignals(True)
        self.trial.setRange(1, n)
        self.trial.setSuffix(f"  of  {n}")
        self.trial.setValue(row.get("accepted_trial") or 1)
        self.trial.blockSignals(False)
        self.show_join()

    def show_join(self):
        key, number = self.join_selection()
        lines = _join_lines(self.joins[key], number)
        self.details.setPlainText(f"Candidate {key}\n" + "\n".join(lines) + "\n" + self.detail_text)

    def live(self):
        s = self.session
        return s.history is self and s.case is self.case and s.epoch == self.epoch and not s.w._closing

    def busy(self, value):
        for w in (self.table,self.image,self.method,self.status):
            w.setEnabled(not value)
        self.back.setEnabled(not value and self.page_number > 0)
        self.next.setEnabled(not value and self.has_more)
        self.export.setEnabled(not value and self.ticket is not None)

    def start(self):
        def ready(data, error):
            if not self.live():
                return
            if error:
                self.notice.setText(error)
                return
            images, methods = data
            for key, path in images:
                self.image.addItem(f"{Path(path).name} · {key[:10]}",key)
                self.image.setItemData(self.image.count()-1, path+"\n"+key, Qt.ToolTipRole)
            for name in methods:
                self.method.addItem(name,name)
            for cb in (self.image,self.method,self.status):
                cb.currentIndexChanged.connect(lambda _:self.refresh(0))
            self.refresh(0)
        self.session.submit(self.case.options,ready)

    def refresh(self, number):
        if not self.live() or self.session.job:
            return
        self.busy(True)
        self.set_joins([])
        self.ticket = self.analysis = None
        self.details.clear()
        self.page_number = number
        self.page_label.setText(f"Page {number+1}")
        args = self.image.currentData(),self.method.currentData(),self.status.currentData(),number
        self.session.submit(lambda:self.case.page(*args),self.display)

    def display(self, result, error):
        if not self.live():
            return
        self.rows,self.has_more = result if not error else ([],False)
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self.rows))
        for n,r in enumerate(self.rows):
            pending = r["history_state"]=="Pending"
            method = r["method"] or ""
            values = (r["started_utc"][:19].replace("T"," "),Path(r["selected_path"]).name,
                      "F4 · FAT32" if method.startswith("F4") else "F5 + F6" if "F6" in method else "F5" if method else "—",
                      r["verification"] or "—","Unresolved" if pending else r["status"],
                      "—" if pending else str(r["output_count"]), r["run_id"][:12])
            for i,val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setData(Qt.UserRole,r["run_id"])
                item.setToolTip({0:r["started_utc"],1:r["selected_path"],2:method,6:r["run_id"]}.get(i,val))
                self.table.setItem(n,i,item)
        self.table.blockSignals(False)
        self.busy(False)
        self.notice.setText(error or ("Select a run to review the database copy." if self.rows else "No matching runs."))

    def selected_id(self):
        idx = self.table.selectionModel().selectedRows()
        return self.rows[idx[0].row()]["run_id"] if len(idx)==1 else None

    def select(self):
        self.set_joins([])
        self.ticket = self.analysis = None
        self.export.setEnabled(False)
        self.details.clear()
        rid = self.selected_id()
        if not self.live() or not rid or self.session.job:
            return
        row = next(r for r in self.rows if r["run_id"] == rid)
        if row["history_state"]=="Pending":
            self.notice.setText("Unresolved · no final record")
            self.details.setPlainText(f"Run  {rid}\nStarted  {row['started_utc']}\n"
                                      f"{row['history_note'] or 'Outcome unknown.'}\nExpected location  runs/run_{rid}")
            return
        self.busy(True)
        self.notice.setText("Checking the stored record…")
        def load():
            a,digest = self.case.detail(rid)
            return a,digest,describe(self.case,a,digest)
        def done(result,error):
            if not self.live():
                return
            if rid != self.selected_id():
                self.busy(False)
                self.select()
                return
            if error:
                self.notice.setText("Record inconsistent · export unavailable")
                self.details.setPlainText(error)
            else:
                self.analysis,digest,detail = result
                self.ticket = (self.epoch,self.case.id,row["image_id"],rid,digest,object())
                self.detail_text = detail
                self.details.setPlainText(detail)
                self.set_joins(self.analysis.record.get("candidates", []))
                self.notice.setText("History saved · viewing the database copy")
            self.busy(False)
        self.session.submit(load,done)

    def reject(self):
        self.ticket = None
        super().reject()
