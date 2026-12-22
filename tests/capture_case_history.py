"""Private H01-H10 capture. Only the parent coordinates separate app processes."""
import argparse
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM","windows" if os.name=="nt" else "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QDialog,QFileDialog,QMainWindow,QMessageBox
from tests.capture_run_report import save, stamp, monitor
from tests.test_recovery_window import wait_until, occupied, sha
from tests.carving_samples import A1,A3,member,original,png
from tests.run_report_samples import make_recovery,make_carving,layout,payload,finish,full_search_image
from src.png_fragments import FragmentOptions
from src.evidence import ReadCancelled
from src.run_report import Analysis

PROJECT = Path(__file__).resolve().parents[1]
REFERENCE = "DF-08 · 教学 & A"
ANALYST = "分析员 李"


def now():
    return datetime.now(UTC).isoformat()


def rel(p):
    return p.relative_to(ROOT).as_posix()


def observe(path):
    start=now()
    digest=sha(path)
    return dict(start=start, end=now(), size=path.stat().st_size, sha256=digest)


def inventory(folder):
    return {k:dict(size=(folder/k).stat().st_size,sha256=v) for k,v in stamp(folder).items()}


def shot(widget,path):
    QApplication.processEvents()
    assert widget.grab().save(str(path))


def rejects(call):
    try:
        call()
    except (ValueError, OSError, sqlite3.Error) as e:
        return str(e)
    raise AssertionError("Unexpected acceptance")


class Desktop:
    def __init__(self,w):
        self.w,self.s=w,w.cases
        self.reports=[]

    def wait(self):
        wait_until(lambda:self.w._worker is None and self.s.job is None)
        QApplication.processEvents()

    def create(self, folder, label=REFERENCE, description="Two independent runs on one image"):
        folder.mkdir(exist_ok=True)
        def fill(dialog):
            dialog.location.setText(str(folder))
            self.preview = Path(dialog.preview.text())
            dialog.analyst.setText(ANALYST)
            dialog.reference.setText(" ")
            dialog.accept()
            assert not dialog.result()
            dialog.reference.setText(label)
            dialog.description.setPlainText(description)
            dialog.accept()
            return dialog.result()
        with patch.object(sys.modules["case_view"].NewCase,"exec",fill):
            self.s.create_action.trigger()
        self.wait()
        c=self.s.case
        assert c and c.root.parent==folder and c.root==self.preview, self.s.message.text()
        save(folder/"input.json",dict(reference=label,analyst=ANALYST,description=description,
                                       case_id=c.id,folder=rel(c.root)))
        return c

    def open_case(self,path):
        with patch.object(QFileDialog,"getExistingDirectory",return_value=str(path)):
            self.s.open_action.trigger()
        self.wait()
        assert self.s.case and self.s.case.root == path,self.s.message.text()
        assert not self.w.baseline and not self.w._can_scan() and self.w._latest_run is None
        return self.s.case

    def image(self,path):
        with patch.object(QFileDialog,"getOpenFileName",return_value=(str(path),"")):
            self.w.open_button.click()
        self.wait()
        assert self.s.image_id and self.w._integrity=="Baseline recorded", self.s.message.text()
        self.verify()

    def verify(self):
        self.w.verify_button.click()
        self.wait()
        assert self.w._integrity=="Match",self.w.detail_label.text()

    def run(self,path,recovery=False,fragments=False):
        if recovery:
            v=self.w.directory_view
            self.w.tabs.setCurrentWidget(v)
            v.read_button.click()
            self.wait()
            v.table.selectRow(1)
            assert v.selected_entry().name=="?SB_TEST.PDF"
            button=v.recover_button
        else:
            v=self.w.carving_view
            self.w.tabs.setCurrentWidget(v)
            v.fragments.setChecked(fragments)
            button=v.scan_button
        assert button.isEnabled()
        before=observe(path)
        click=now()
        button.click()
        self.wait()
        complete=now()
        after=observe(path)
        assert before["sha256"]==after["sha256"]
        a=self.w._latest_run
        assert a and a.binding and "History saved" in self.s.message.text(),self.s.message.text()
        r=a.record
        assert r["image"]["sha256"]==after["sha256"]
        assert json.loads((a.folder/"run.json").read_bytes())==r
        return a,dict(run_id=r["run_id"],image_id=self.s.image_id,before=before,click=click,
                      complete=complete,after=after,folder=rel(a.folder),history=self.s.message.text())

    def history(self):
        self.s.history_action.trigger()
        self.wait()
        h=self.s.history
        assert h and h.isVisible(), self.s.message.text()
        return h

    def select(self,h,n):
        h.table.selectRow(n)
        self.wait()
        assert h.ticket and h.export.isEnabled(),h.notice.text()+h.details.toPlainText()[:180]
        return h.analysis

    def export(self,folder,tag,h=None,trial=None):
        previous=self.w._latest_run
        a=h.analysis if h else previous
        (h.export if h else self.w.export_button).click()
        d=self.w._export_dialog
        assert d and d.reference.isReadOnly() and d.reference.text()==self.s.case.info["reference"]
        d.prepared.setText("Report reviewer")
        if trial:
            d.include.click()
            assert d.trial.value()==trial
        with monitor(a.image_path,a.folder),patch.object(QFileDialog,"getExistingDirectory",
                                                         return_value=str(self.s.case.root/"exports")):
            d.save.click()
            assert d.job is not None
            wait_until(lambda:d.job is None)
        assert d.published and d.status.text()=="Export complete",d.detail.text()
        shot(d,folder/(tag+"_export.png"))
        req=d.request
        self.reports.append(dict(tag=tag,export=rel(d.published),run_id=a.record["run_id"],
            binding=a.binding,warning=a.warning or None,saved_run=bool(a.folder),historical=bool(h),
            export_reopens=0,input=dict(reference=req.reference,prepared_by=req.prepared_by,
                selection=req.selection,export_id=req.export_id,exported_utc=req.exported_utc)))
        d.reject()
        QApplication.processEvents()
        assert self.w._latest_run is previous

    def first(self,folder,path):
        c=self.create(folder)
        self.image(path)
        runs=[]
        for n in range(2):
            if n:
                self.verify()
            a,entry=self.run(path,recovery=True)
            assert a.record["status"]=="Extracted"
            entry["first_inventory"]=inventory(c.root/"runs"/("run_"+(runs or [entry])[0]["run_id"]))
            runs.append(entry)
            shot(self.w,folder/f"A_recovery_{n+1}.png")
            h=self.history()
            selected=self.select(h,0)
            assert selected.record==a.record
            entry["detail"]=h.details.toPlainText()
            h.reject()
        assert len({v["run_id"] for v in runs})==2
        save(folder/"A.json",runs)

    def restart(self,folder,offline):
        # No A state or expected run IDs are read by either new interpreter.
        c=self.open_case(next(folder.glob("case_*")))
        h=self.history()
        assert len(h.rows)==2 and not self.w.export_button.isEnabled()
        seen=[]
        for n in (1,0):
            a=self.select(h,n)
            rid=a.record["run_id"]
            assert rid==h.table.item(n,0).data(Qt.UserRole)
            tag=("O" if offline else "B")+"_"+str(2-n)
            shot(h,folder/(tag+"_history.png"))
            seen.append(dict(run_id=rid,image_id=a.binding["image_id"],case_id=a.binding["case_id"],
                row=[h.table.item(n,i).text() for i in range(7)],detail=h.details.toPlainText(),
                verification=a.record["image"]["verification"],status=a.record["status"]))
            if offline:
                assert not a.image_path.exists()
                self.export(folder,tag,h)
        h.reject()
        assert not self.w.baseline and self.w._latest_run is None and not self.w._can_scan()
        if offline:
            save(folder/"O.json",dict(rows=seen,reports=self.reports))
        else:
            save(folder/"B.json",dict(rows=seen,first_inventory=inventory(c.root/"runs"/("run_"+seen[0]["run_id"]))))

    def related(self,temp):
        f=ROOT/"H01"
        c=self.create(f,"教学 & Test "+("ABC"*30),"A long description. "*100+"END")
        with patch.object(QFileDialog,"getExistingDirectory",return_value=""):
            self.s.open_action.trigger()
        assert self.s.case is c
        shot(self.w,f/"header.png")
        source=temp/"one"/"same.dd"
        source.parent.mkdir()
        source.write_bytes(png())
        self.image(source)
        first=self.s.image_id
        self.image(source)
        assert first==self.s.image_id
        source.write_bytes(png()+b"changed")
        failed,change=self.run(source)
        assert failed.record["image"]["verification"]=="Mismatch"
        self.image(source)
        second=self.s.image_id
        other=temp/"two"/source.name
        other.parent.mkdir()
        other.write_bytes(source.read_bytes())
        self.image(other)
        third=self.s.image_id
        assert len({first,second,third})==3
        success,ok=self.run(other)
        self.export(ROOT/"H08","current")
        save(ROOT/"H03"/"observations.json",dict(change=change,success=ok,ids=[first,second,third]))
        with patch.object(QFileDialog,"getExistingDirectory",return_value=str(temp)):
            self.s.open_action.trigger()
            self.wait()
        assert self.s.case is c and self.w._latest_run is success
        old_id=c.id
        c2=self.create(ROOT/"H04",c.info["reference"])
        assert c2.id!=old_id and not self.w.baseline and not self.w._latest_run
        self.image(other)
        assert self.s.image_id!=third and not c2.page()[0]
        save(ROOT/"H04"/"isolation.json",dict(first=old_id,second=c2.id,image=self.s.image_id,empty=True))
        self.open_case(c.root)
        self.image(other)
        latest,_=self.run(other)
        h=self.history()
        by_id={r["run_id"]:i for i,r in enumerate(h.rows)}
        self.select(h,by_id[failed.record["run_id"]])
        shot(h,ROOT/"H08"/"failed_history.png")
        self.export(ROOT/"H08","mismatch",h)
        self.select(h,by_id[success.record["run_id"]])
        self.export(ROOT/"H08","previous",h)
        folder=self.s.case.root/"exports"
        for mode in ("cancel","stale"):
            before=stamp(folder)
            h.export.click()
            d=self.w._export_dialog
            with patch.object(QFileDialog,"getExistingDirectory",return_value=str(folder)):
                d.save.click()
                assert d.job.wait(20000)
                if mode=="cancel":
                    d.cancel.click()
                else:
                    h.table.clearSelection()
                wait_until(lambda:d.job is None)
            assert stamp(folder)==before
            if self.w._export_dialog:
                d.reject()
        h.reject()
        assert self.w._latest_run is latest
        save(ROOT/"H08"/"reports.json",dict(reports=self.reports,latest=latest.record["run_id"],
                                               unchanged=["cancel","stale"]))
        self.reports=[]
        self.create(ROOT/"H05")
        checks=[]
        for name in ("occupied","zeros","reversed","damaged"):
            path=temp/(name+".dd")
            if name=="occupied":
                occupied(path)
            else:
                path.write_bytes(bytes(4096) if name=="zeros" else member(A3,path.name))
            self.image(path)
            a,entry=self.run(path,recovery=name=="occupied",fragments=name in ("reversed","damaged"))
            checks.append(entry)
            if name=="reversed":
                assert (a.folder/a.record["outputs"][0]["name"]).read_bytes()==original("PNG")
        h=self.history()
        for i in range(len(h.rows)):
            a=self.select(h,i)
            if a.image_path.stem=="damaged":
                h.trial.setValue(11)
                assert "Join 11" in h.details.toPlainText() and "IDAT CRC mismatch." in h.details.toPlainText()
                shot(h,ROOT/"H05"/"inspected_join.png")
                self.export(ROOT/"H05","damaged",h,11)
        h.reject()
        save(ROOT/"H05"/"scans.json",dict(checks=checks,reports=self.reports))
        self.reports=[]

    def synthetic(self,temp):
        cases = ("plan","read","cancel","limit","setup","manifest","files","trials")
        for name in ("H06","H09"):
            c = self.create(ROOT/name)
            folder=c.root/"runs"
            rows=[]
            displayed=[]
            for test in (cases[:6] if name=="H06" else cases[6:]):
                source=temp/(test+".dd")
                if test in ("plan","setup"):
                    job=make_recovery(source,source.parent if test=="setup" else folder,test=="plan")
                else:
                    data=layout(payload())+png()
                    if test=="trials":
                        data=full_search_image()
                    if test=="files":
                        damaged=bytearray(png())
                        damaged[29]^=1
                        data=png()*64+bytes(damaged)+png()*64
                    job=make_carving(source,folder,data,FragmentOptions(max_trials=1)
                                      if test=="limit" else FragmentOptions())
                before=sha(source)
                im=c.register(job.baseline)
                rid=job.run_id if hasattr(job,"run_id") else job.plan.run_id
                c.reserve(im,rid,job.started,job.baseline)
                if test=="read":
                    with patch.object(job,"_block",side_effect=ReadCancelled):
                        a=finish(job)
                elif test=="cancel":
                    job.run()
                    job.cancelled.set()
                    a=Analysis(job.finalize(True),source,job.output.published,job.warning)
                elif test=="manifest":
                    with patch("src.carving_output.CarvingOutput.publish",side_effect=OSError("Simulated log failure")):
                        a=finish(job)
                else:
                    a=finish(job)
                assert before==sha(source)
                a=replace(a,binding=c.binding(im))
                c.save(a)
                if not a.folder:
                    save(ROOT/name/(test+"_memory.json"),a.record)
                assert c.detail(rid)[0].record==a.record
                rows.append(dict(test=test,run_id=rid,source_sha256=before,warning=a.warning or None))
            if name=="H09":
                for n in range(52):
                    c.reserve(im,f"{n:032x}",job.started,job.baseline)
                actual,more=c.page()
                last,_=c.page(page=1)
                assert more and len(actual)==50 and len(last)==4 and len({r["run_id"] for r in actual+last})==54
                assert len(c.page(status="Completed")[0])==2
            self.s.close_action.trigger()
            self.open_case(c.root)
            h=self.history()
            if name=="H09":
                h.status.setCurrentText("Completed")
                self.wait()
            for i,row in enumerate(h.rows):
                a=self.select(h,i)
                displayed.append(dict(run_id=a.record["run_id"],row=[h.table.item(i,k).text() for k in range(7)],
                                      detail=h.details.toPlainText()))
                if a.image_path.stem=="manifest":
                    self.export(ROOT/name,"manifest",h)
                if a.image_path.stem in ("files","manifest","trials"):
                    if a.image_path.stem=="trials":
                        h.candidate.setCurrentIndex(h.candidate.count()-1)
                        h.trial.setValue(h.trial.maximum())
                        assert f"Join {h.trial.maximum()} " in h.details.toPlainText()
                    shot(h,ROOT/name/(a.image_path.stem+"_history.png"))
            h.reject()
            save(ROOT/name/"samples.json",dict(records=rows,displayed=displayed,reports=self.reports))
            self.reports=[]
        from case_store import new_case,open_case
        bad=new_case(temp.parent,"Corruption test","Test analyst")
        # Mutate only a disposable database, never the reporting case.
        try:
            source=temp/"small.dd"
            job=make_carving(source,bad.root/"runs",png())
            im=bad.register(job.baseline)
            rid=job.plan.run_id
            bad.reserve(im,rid,job.started,job.baseline)
            a=replace(finish(job),binding=bad.binding(im))
            bad.save(a)
            (a.folder/a.record["outputs"][0]["name"]).unlink()
            assert bad.detail(rid)[0].record==a.record
            with bad.connection(True) as db:
                db.execute("UPDATE runs SET folder='../wrong'")
            invalid=rejects(lambda:bad.detail(rid))
            with bad.connection(True) as db:
                db.execute("UPDATE runs SET folder=?",("runs/run_"+rid,))
                db.execute("UPDATE run_records SET record_utf8=?",(b"{}",))
            broken=rejects(lambda:bad.detail(rid))
            with bad.connection(True) as db:
                db.execute("PRAGMA user_version=999")
        finally:
            bad.close()
        dbfile=bad.root/"case.sqlite3"
        unchanged=sha(dbfile)
        version=rejects(lambda:open_case(bad.root))
        assert unchanged==sha(dbfile)
        save(ROOT/"H09"/"faults.json",dict(unsafe=invalid,digest=broken,version=version,unchanged=True,
                                            missing_output_preserved=True,pages=[len(actual),len(last)]))

    def controls(self,temp):
        from case_store import new_case,open_case,Case
        f=ROOT/"H07"
        c=self.create(f)
        path=temp/"retry.dd"
        path.write_bytes(png())
        self.image(path)
        obs={}
        with sqlite3.connect(c.root/"case.sqlite3",isolation_level=None) as lock:
            lock.execute("BEGIN IMMEDIATE")
            self.w.scan_image()
            self.wait()
            assert not c.page()[0] and not list((c.root/"runs").iterdir())
            obs["lock"]=self.s.message.text()
            lock.rollback()
        lock.close()
        with patch.object(Case,"save",side_effect=OSError("Injected write failure")):
            self.w.scan_image()
            self.wait()
        a=self.s.unsaved
        assert a and a.folder and c.page()[0][0]["history_state"]=="Pending"
        shot(self.w,f/"retry.png")
        files=stamp(a.folder)
        rid=a.record["run_id"]
        obs["duplicate"]=rejects(lambda:c.reserve(self.s.image_id,rid,a.record["started_utc"],self.w.baseline))
        # Inject a failure inside the transaction, after updating the summary.
        con=sqlite3.connect
        def deny_body(*args,**kw):
            db=con(*args,**kw)
            db.set_authorizer(lambda op,t,*rest:sqlite3.SQLITE_DENY if op==sqlite3.SQLITE_INSERT
                              and t=="run_records" else sqlite3.SQLITE_OK)
            return db
        with patch("sqlite3.connect",side_effect=deny_body):
            obs["rollback"]=rejects(lambda:c.save(a))
        assert c.page()[0][0]["history_state"]=="Pending"
        with c.connection() as db:
            assert not db.execute("SELECT 1 FROM run_records").fetchone()
        with patch.object(Case,"_confirm",side_effect=OSError("Lost commit acknowledgement")):
            self.s.retry_action.trigger()
            self.wait()
            assert self.s.unsaved and c.page()[0][0]["history_state"]=="Final"
        self.s.retry_action.trigger()
        self.wait()
        assert not self.s.unsaved and files==stamp(a.folder)
        assert c.save(a)==c.detail(rid)[1]
        obs.update(retry_id=rid,inventory=files,ack_recovered=True)
        with patch.object(sys.modules["worker"].CarvingWorker,"start",side_effect=RuntimeError("Cannot start")):
            self.w.scan_image()
            self.wait()
        assert c.page(status="Unresolved")[0][0]["history_note"]=="Cannot start"
        save(f/"faults.json",obs)
        g=ROOT/"H10"
        results={}
        alias=temp.parent/"alias"
        try:
            alias.symlink_to(temp,target_is_directory=True)
        except OSError as exc:
            results["alias"]={"tested":False,"reason":str(exc)}
            resolve=Path.resolve
            with patch.object(Path,"resolve",lambda p,*args,**kwargs:resolve(temp if p==alias else p,*args,**kwargs)):
                results["simulated"]=rejects(lambda:new_case(alias,"a","b",sources=(path,)))
        else:
            results["alias"]={"tested":True,"message":rejects(lambda:new_case(alias,"a","b",sources=(path,)))}
            alias.unlink()
        for key,d in (("source",temp),("child",temp/"one"),("run",a.folder),
                      ("export",temp.parent/("export_"+"c"*32)),("pending",temp.parent/".pending_test")):
            d.mkdir(exist_ok=True)
            before=stamp(d)
            results[key]=rejects(lambda:new_case(d,"a","b",sources=(path,)))
            assert stamp(d)==before
        results["second_writer"]=rejects(lambda:open_case(c.root))
        test=new_case(temp.parent,"Test","Test")
        try:
            (test.root/"runs").rename(test.root/"moved")
            (test.root/"runs").mkdir()
            results["replaced"]=rejects(test.page)
        finally:
            test.close()
        self.s.close_action.trigger()
        again=open_case(c.root)
        again.close()
        results["reopened"]=True
        save(g/"faults.json",results)


def child(mode, temp):
    sys.path.insert(0,str(PROJECT/"src"))
    def drive():
        w=next(x for x in QApplication.topLevelWidgets() if x.windowTitle()=="ForensicScope")
        if os.name=="nt":
            assert QApplication.platformName()=="windows"
        w.resize(1000,680)
        QApplication.processEvents()
        assert w.width()<=1000 and w.height()<=680 and w.tabs.count()==5
        buttons=[w.cases.button,w.open_button,w.verify_button,w.export_button,w.cancel_button]
        assert all(b.isVisible() and w.rect().contains(b.geometry()) for b in buttons)
        assert all(not a.geometry().intersects(b.geometry()) for a,b in zip(buttons,buttons[1:]))
        ui=Desktop(w)
        h=ROOT/"H02"
        try:
            with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
                if mode=="A":
                    ui.first(h,temp/"02_working_image.dd")
                elif mode in ("B","O"):
                    ui.restart(h,mode=="O")
                else:
                    ui.related(temp)
                    ui.synthetic(temp)
                    ui.controls(temp)
        finally:
            with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
                w.close()
                wait_until(lambda:not w.isVisible() and not w._worker and not w.cases.job)
        print(mode,"desktop finished",os.getpid(),flush=True)
        return 0
    def hidden(show):
        def wrapper(widget):
            widget.setAttribute(Qt.WA_DontShowOnScreen)
            show(widget)
        return wrapper
    with patch.object(QApplication,"exec",staticmethod(drive)),patch.object(QMainWindow,"show",hidden(QMainWindow.show)), \
            patch.object(QDialog,"show",hidden(QDialog.show)):
        runpy.run_path(str(PROJECT/"src"/"main.py"),run_name="__main__")


def parent():
    ROOT.mkdir()
    for j in range(1,11):
        (ROOT/f"H{j:02}").mkdir()
    logs=ROOT/"processes"
    logs.mkdir()
    processes=[]
    def launch(mode,temp,expected=0):
        args=[sys.executable,"-B","-m","tests.capture_case_history","--child",mode,
              "--evidence-dir",str(ROOT),"--temp",str(temp)]
        start=now()
        with (logs/(mode+".out.txt")).open("xb") as out,(logs/(mode+".err.txt")).open("xb") as err:
            p=subprocess.Popen(args,executable=sys.executable,stdout=out,stderr=err)
            code=p.wait()
        event=dict(mode=mode,pid=p.pid,started=start,ended=now(),exit_code=code,command=args)
        save(logs/(mode+".json"),event)
        processes.append(event)
        print(mode,p.pid,code,flush=True)
        if code!=expected:
            raise RuntimeError((logs/(mode+".err.txt")).read_text(encoding="utf-8")[-1800:])
    with TemporaryDirectory(dir=PROJECT/"tests",prefix="T1_") as scratch:
        temp=Path(scratch)/"evidence"
        temp.mkdir()
        source=temp/"02_working_image.dd"
        with ZipFile(A1) as z,z.open(source.name) as stream,source.open("xb") as dst:
            shutil.copyfileobj(stream,dst)
        launch("A",temp)
        launch("B",temp)
        h=ROOT/"H02"
        reference=original("PDF")
        results=[]
        for entry in json.loads((h/"A.json").read_bytes()):
            folder=ROOT/entry["folder"]
            record=json.loads((folder/"run.json").read_bytes())
            o,=record["outputs"]
            lo,hi=o["source_range"]
            with source.open("rb") as raw:
                raw.seek(lo)
                data=raw.read(hi-lo)
            assert data==reference==(folder/o["name"]).read_bytes()
            results.append(dict(run_id=record["run_id"],source_range=[lo,hi],size=len(data),
                                sha256=sha256(data).hexdigest(),reference_sha256=sha256(reference).hexdigest(),
                                identical=True))
        save(h/"bytes.json",results)
        source.unlink()  # only our temporary copy
        launch("O",temp)
        launch("X",temp)
        launch("K",temp,17)
        from src.case_store import open_case
        c=open_case(next((ROOT/"H07"/"crash").glob("case_*")))
        try:
            assert c.page()[0][0]["history_state"]=="Pending"
            save(ROOT/"H07"/"reopened.json",c.page()[0])
        finally:
            c.close()
    cases=[dict(case=f"H{j:02}",path=f"H{j:02}",mode=kind,expected=expect,
                evidence=sorted(rel(p) for p in (ROOT/f"H{j:02}").rglob("*") if p.is_file()))
           for j,(kind,expect) in enumerate((
             ("desktop","Create, cancel and reopen"),("A, B and O","Two independent extracted runs"),
             ("desktop","Mismatch remains bound to original"),("desktop","Case isolation"),
             ("desktop","Reject occupied, empty scan, reversed and damaged PNG"),
             ("worker + desktop","Preserve six different zero-output records"),
             ("desktop + injection + child K","Retry and preserve unresolved"),
             ("desktop","Bound reports and cancellation"),("worker + desktop","Paging and integrity"),
             ("path tests","Reject unsafe paths and respect lock")),1)]
    origins = ["Synthetic case + temporary images", "Assignment 1 / 02_working_image.dd",
               "Temporary same-name PNG images", "Separate case on same temporary image",
               "Synthetic FAT32 and zero image + Assignment 3 reversed and damaged PNG",
               "Synthetic + fault injection", "Synthetic + child process K",
               "H01 case, live and historical", "Synthetic large records and disposable copies",
               "Temporary folders and simulated resolution if OS refused a link"]
    for entry,origin in zip(cases,origins):
        code=entry["case"]
        owner="H01" if code in ("H03","H08") else code
        files=entry["evidence"]
        entry["source"]=origin
        entry["observations"]=[f for f in files if f.count("/")==1 and f.endswith(".json")]
        user=ROOT/owner/"input.json"
        entry["input"]=rel(user) if user.exists() else None
        entry["runs"]=[]
        entry["not_run"]=[]
        if code=="H10":
            alias=json.loads((ROOT/code/"faults.json").read_bytes())["alias"]
            if not alias["tested"]:
                entry["not_run"].append(alias["reason"])
        for path in sorted((ROOT/owner).rglob("run.json"))+sorted((ROOT/owner).glob("*_memory.json")):
            r=json.loads(path.read_bytes())
            entry["runs"].append(dict(run_id=r["run_id"],record=rel(path),image=r["image"]["name"],
                verification=r["image"]["verification"],status=r["status"],output_count=r["output_count"]))
    save(ROOT/"cases.json",dict(cases=cases,processes=processes))
    print("Captured H01-H10",ROOT.name)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser=argparse.ArgumentParser()
    parser.add_argument("--evidence-dir",type=Path,required=True)
    parser.add_argument("--child",choices=("A","B","O","X","K"))
    parser.add_argument("--temp",type=Path)
    args=parser.parse_args()
    ROOT=args.evidence_dir.resolve()
    if args.child=="K":
        from src.case_store import new_case
        parent_dir=ROOT/"H07"/"crash"
        parent_dir.mkdir()
        c=new_case(parent_dir,"Crash fixture","Synthetic")
        w=make_carving(args.temp/"K.dd",c.root/"runs",png())
        im=c.register(w.baseline)
        c.reserve(im,w.plan.run_id,w.started,w.baseline)
        os._exit(17)  # deliberate termination of this isolated fixture process only
    if args.child:
        child(args.child,args.temp)
    else:
        parent()
