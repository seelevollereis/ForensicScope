"""Serialize case operations without sharing SQLite connections or blocking Qt."""
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Slot, Qt
from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox, QToolButton, QSizePolicy

if __package__:
    from .case_store import new_case, open_case
    from .case_view import History, NewCase, plain
    from .report_dialog import ReportDialog
    from .run_report import Analysis
else:
    from case_store import new_case, open_case
    from case_view import History, NewCase, plain
    from report_dialog import ReportDialog
    from run_report import Analysis


class Operation(QThread):
    def __init__(self, parent, call, then):
        super().__init__(parent)
        self.call, self.then = call,then
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.call()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"


class CaseSession(QObject):
    def __init__(self, owner, header, layout):
        super().__init__(owner)
        self.w = owner
        self.case = self.image_id = self.job = self.history = self.unsaved = None
        self.epoch = 0
        self.button = QToolButton()
        self.button.setPopupMode(QToolButton.InstantPopup)
        self.button.setFixedSize(140,34)
        self.button.setText("Case · No case")
        self.menu = QMenu(self.button)
        self.button.setMenu(self.menu)
        self.create_action = self.menu.addAction("New Case", self.create)
        self.open_action = self.menu.addAction("Open Case", self.open)
        self.history_action = self.menu.addAction("Run History", self.show_history)
        self.retry_action = self.menu.addAction("Retry Save", self.retry)
        self.register_action = self.menu.addAction("Retry Image Registration", self.register)
        self.close_action = self.menu.addAction("Close Case", self.close_case)
        header.insertWidget(1,self.button)
        self.message = plain()
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.message.hide()
        layout.addWidget(self.message)

    @property
    def busy(self):
        return self.job is not None or self.history is not None

    def idle(self):
        return not (self.busy or self.w._closing or self.w._worker or self.w._export_dialog)

    def controls(self):
        self.button.setEnabled(self.idle())
        self.history_action.setEnabled(self.case is not None)
        self.close_action.setEnabled(self.case is not None)
        self.retry_action.setVisible(self.unsaved is not None)
        self.register_action.setVisible(bool(self.case and self.w.baseline and not self.image_id))

    def notice(self, text):
        self.message.setText(text)
        self.message.setToolTip(text)
        self.message.setVisible(bool(text))

    def submit(self, call, then):
        if self.job:
            raise RuntimeError("A case operation is already running.")
        job = self.job = Operation(self,call,then)
        job.finished.connect(self.done)
        self.w._buttons()
        job.start()

    @Slot()
    def done(self):
        job = self.job
        if job is None or self.sender() is not job:
            return
        job.wait()
        self.job = None
        try:
            job.then(job.result,job.error)
        finally:
            job.deleteLater()
            self.w._buttons()
            if self.w._closing and not self.job and not self.w._worker:
                QTimer.singleShot(0,self.w.close)

    def allow_loss(self):
        if not self.unsaved:
            return True
        return QMessageBox.question(self.w,"History not saved",
            "The pending result has not been stored. Discard the in-memory retry and continue?",
            QMessageBox.Yes | QMessageBox.No,QMessageBox.No) == QMessageBox.Yes

    def confirm(self):
        if not self.allow_loss():
            return False
        if self.case or self.w.baseline:
            return QMessageBox.question(self.w,"Change case",
                "Changing cases clears the active image and analysis. Continue?",
                QMessageBox.Yes | QMessageBox.No,QMessageBox.No) == QMessageBox.Yes
        return True

    def sources(self):
        return (self.w.baseline.path,) if self.w.baseline else ()

    def create(self):
        if not self.idle():
            return
        dialog = NewCase(self.w)
        if dialog.exec() and self.idle() and self.confirm():
            self.submit(partial(new_case,dialog.location.text(),*dialog.values,self.sources(),
                                preview_id=dialog.preview_id),self.switch)
        dialog.deleteLater()

    def open(self):
        if not self.idle():
            return
        path = QFileDialog.getExistingDirectory(self.w,"Select a case_<id> directory")
        if path and self.idle() and self.confirm():
            self.submit(partial(open_case,path,self.sources()),self.switch)

    def close_case(self):
        if self.idle() and self.case and self.confirm():
            self.switch(None,None)

    def switch(self, case, error):
        if error:
            self.notice(error)
            return
        if self.w._closing:
            if case:
                case.close()
            return
        if self.case:
            self.case.close()
        self.epoch += 1
        self.case,self.image_id,self.unsaved = case,None,None
        self.w.clear_case_image()
        title = "Case · "+case.info["reference"] if case else "Case · No case"
        title = self.button.fontMetrics().elidedText(title, Qt.ElideRight, 112)
        self.button.setText(title.replace("&","&&"))
        self.button.setToolTip((case.info["reference"]+" · "+case.info["analyst"]+"\n"+str(case.root)) if case else "")
        self.notice("Case opened · New analysis folders will be saved in "+str(case.root/"runs") if case else "")
        self.w._buttons()

    def register(self):
        case,base = self.case,self.w.baseline
        if not case or not base or self.image_id or not self.idle():
            return
        self.notice("Registering image…")
        def registered(image_id, error):
            if self.case is case and self.w.baseline is base:
                self.image_id = image_id
                self.notice("Image registration failed · "+error if error else
                            f"Image {image_id[:12]} · Results in {case.root/'runs'}")
        self.submit(partial(case.register, base),registered)

    def prepare(self, worker, begin, valid):
        case = self.case
        if not case:
            begin()
            return
        rid = worker.run_id if hasattr(worker,"run_id") else worker.plan.run_id
        epoch,image = self.epoch,self.image_id
        worker.case_context = (epoch,case,image,rid)
        self.notice("Registering analysis…")
        def reserved(_, error):
            current = (self.epoch==epoch and self.case is case and self.image_id==image
                       and not self.w._closing and self.w.baseline is worker.baseline)
            if error:
                self.notice("Analysis not started · "+error)
                worker.deleteLater()
                return
            if current and valid():
                try:
                    case.check()
                    begin()
                    return
                except Exception as exc:
                    note = str(exc)
                    if self.w._worker is worker:
                        self.w._worker = None
            else:
                note = "Analysis cancelled before start."
            worker.deleteLater()
            self.submit(partial(case.not_started,rid,note),lambda _,e:self.notice(e or note))
        self.submit(partial(case.reserve,image,rid,worker.started,worker.baseline),reserved)

    def current(self, worker):
        ctx = getattr(worker,"case_context",None)
        if not ctx:
            return self.case is None
        epoch,case,image,rid = ctx
        if not (epoch==self.epoch and case is self.case and image==self.image_id):
            return False
        try:
            case.check()
        except (ValueError,OSError):
            return False
        return rid == (worker.run_id if hasattr(worker,"run_id") else worker.plan.run_id)

    def snapshot(self,worker,record):
        path = worker.baseline.path
        folder = worker.output.published if worker.output else None
        ctx = getattr(worker,"case_context",None)
        binding = ctx[1].binding(ctx[2]) if ctx else None
        protected = (path.parent.resolve(),path.resolve().parent)
        if ctx:
            protected += (ctx[1].root/"runs",)
        return Analysis(record,path,folder,worker.warning,binding,protected)

    def finished(self,worker):
        ctx = getattr(worker,"case_context",None)
        if not ctx or worker.report is None:
            return
        epoch,case,image,rid = ctx
        if self.epoch != epoch or self.case is not case or self.image_id != image or worker.report["run_id"] != rid:
            return
        self.unsaved = self.snapshot(worker,worker.report)
        self.save()

    def retry(self):
        if self.idle() and self.unsaved:
            self.save()

    def save(self):
        a,case = self.unsaved,self.case
        self.notice("Saving run history…")
        def saved(digest,error):
            if self.case is not case or self.unsaved is not a:
                return
            if error:
                self.notice("History not saved · Case → Retry Save · "+error)
            else:
                self.unsaved = None
                self.notice(f"History saved · {a.record['status']} · Run {a.record['run_id']}")
        self.submit(partial(case.save,a),saved)

    def show_history(self):
        if not self.idle() or not self.case:
            return
        h = self.history = History(self)
        h.finished.connect(self.history_closed)
        h.show()
        h.start()

    @Slot(int)
    def history_closed(self, result):
        h = self.history
        if h and self.sender() is h:
            self.history = None
            h.deleteLater()
            self.w._buttons()

    def export_history(self,h):
        if (not h.live() or not h.ticket or self.job or self.w._export_dialog
                or h.ticket[3]!=h.selected_id()):
            return
        ticket = h.ticket
        def active():
            return (h.live() and ticket is h.ticket and not self.job and
                    ticket[3] == h.selected_id() and h.analysis is not None)
        d = ReportDialog(self.w,h.analysis,h.join_selection(),history=h,valid=active)
        self.w.show_export(d)
