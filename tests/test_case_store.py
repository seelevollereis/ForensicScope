import sqlite3
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch
from pathlib import Path

from src.case_store import new_case, open_case, Case
from tests.run_report_samples import ReportCase, make_carving, make_recovery, finish, png


class Storage(ReportCase):
    def setUp(self):
        super().setUp()
        self.c = new_case(self.dest, " 教学 & 01 ", "李")
        self.addCleanup(self.c.close)

    def prepare(self, recovery=False):
        w = (make_recovery(self.image, self.c.root/"runs") if recovery
             else make_carving(self.image, self.c.root/"runs", png()))
        im = self.c.register(w.baseline)
        rid = w.run_id if recovery else w.plan.run_id
        self.c.reserve(im, rid, w.started, w.baseline)
        a = replace(finish(w), binding=self.c.binding(im))
        return w, im, rid, a

    def test_h01_empty_description_and_lock(self):
        self.assertEqual(self.c.info["reference"], "教学 & 01")
        self.assertIsNone(self.c.info["description"])
        with self.assertRaises(OSError):
            open_case(self.c.root)
        self.c.close()
        c = open_case(self.c.root)
        self.addCleanup(c.close)
        self.assertEqual(c.id, self.c.id)
        for v in (" ", "\0bad"):
            with self.assertRaises(ValueError):
                new_case(self.dest, v, "someone")
        self.assertFalse((self.dest/"case.sqlite3").exists())

    def test_h02_two_directories(self):
        a, b = self.prepare(True), self.prepare(True)
        self.assertEqual(a[1], b[1])
        self.assertNotEqual(a[2], b[2])
        for row in (a, b):
            self.c.save(row[3])
        self.c.close()
        c = open_case(self.c.root)
        self.addCleanup(c.close)
        for _, im, rid, original in (a, b):
            recovered = c.detail(rid)[0]
            self.assertEqual(recovered.record, original.record)
            self.assertEqual(recovered.binding, c.binding(im))
        self.assertEqual(len(c.page()[0]), 2)

    def test_h03_image_keys(self):
        w, im, _, _ = self.prepare()
        self.assertEqual(im, self.c.register(w.baseline))
        peer = self.root/"elsewhere"/self.image.name
        peer.parent.mkdir()
        peer.write_bytes(png())
        self.assertNotEqual(im, self.c.register(replace(w.baseline, path=peer)))
        self.image.write_bytes(b"b"*len(png()))
        self.assertNotEqual(im, self.c.register(replace(w.baseline, sha256=sha256(self.image.read_bytes()).hexdigest())))

    def test_h04_other_case(self):
        _, im, rid, a = self.prepare()
        other = new_case(self.dest, "教学 & 01", "李")
        self.addCleanup(other.close)
        self.assertNotEqual(other.id, self.c.id)
        with self.assertRaises(ValueError):
            other.save(a)
        with self.assertRaises(ValueError):
            self.c.save(replace(a, binding=other.binding(im)))
        self.assertFalse(other.page()[0])

    def test_h07_rollback_retry_conflict(self):
        w, im, rid, a = self.prepare()
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.reserve(im, rid, w.started, w.baseline)
        with self.c.connection(True) as db:
            db.execute("INSERT INTO run_records VALUES(?,?,?)", (rid,b"wrong","bad"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.save(a)
        self.assertEqual(self.c.page()[0][0]["history_state"], "Pending")
        with self.c.connection(True) as db:
            db.execute("DELETE FROM run_records WHERE run_id=?", (rid,))
        with patch.object(Case, "_confirm", side_effect=OSError("lost acknowledgment")):
            with self.assertRaises(OSError):
                self.c.save(a)
        self.assertEqual(self.c.page()[0][0]["history_state"], "Final")
        self.assertEqual(self.c.save(a), self.c.save(a))
        with self.assertRaises(ValueError):
            self.c.save(replace(a, record={**a.record, "reason":"conflict"}))
        self.assertEqual(self.c.detail(rid)[0].record, a.record)

    def test_h09_paging_and_body_isolation(self):
        w, im, rid, a = self.prepare()
        self.c.save(a)
        with self.c.connection(True) as db:
            for i in range(102):
                db.execute("INSERT INTO runs(run_id,image_id,history_state,started_utc) VALUES(?,?,'Pending',?)",
                           (f"{i:032x}", im, w.started))
        real = sqlite3.connect
        def denied(*args, **kw):
            db = real(*args, **kw)
            db.set_authorizer(lambda op,t,*rest: sqlite3.SQLITE_DENY if op==sqlite3.SQLITE_READ
                              and t=="run_records" else sqlite3.SQLITE_OK)
            return db
        with patch("sqlite3.connect", side_effect=denied):
            ids = [r["run_id"] for j in range(3) for r in self.c.page(im, page=j)[0]]
            self.assertEqual(len(set(ids)),103)
            self.assertEqual(ids,sorted(ids,reverse=True))
            self.assertEqual(self.c.page(status="Completed")[0][0]["run_id"],rid)
            self.assertEqual(len(self.c.page(status="Unresolved")[0]),50)
        for key,value in [("folder","../x"),("output_count",55),("reason","changed")]:
            with self.c.connection(True) as db:
                old = db.execute(f"SELECT {key} FROM runs WHERE run_id=?", (rid,)).fetchone()[0]
                db.execute(f"UPDATE runs SET {key}=? WHERE run_id=?", (value,rid))
            with self.assertRaises(ValueError):
                self.c.detail(rid)
            with self.c.connection(True) as db:
                db.execute(f"UPDATE runs SET {key}=? WHERE run_id=?", (old,rid))
        with self.c.connection(True) as db:
            db.execute("UPDATE run_records SET record_utf8=?", (b"{}",))
        with self.assertRaises(ValueError):
            self.c.detail(rid)

    def test_h09_bad_version_no_write(self):
        with self.c.connection(True) as db:
            db.execute("PRAGMA user_version=900")
        self.c.close()
        dbfile=self.c.root/"case.sqlite3"
        b=dbfile.read_bytes()
        with self.assertRaises(ValueError):
            open_case(self.c.root)
        self.assertEqual(dbfile.read_bytes(),b)

    def test_h10_protected_and_replaced(self):
        for name in ("run_"+"a"*32, "export_"+"b"*32,".pending_fake"):
            folder = self.root/name
            folder.mkdir()
            with self.assertRaises(ValueError):
                new_case(folder,"x","y")
        with self.assertRaises(ValueError):
            new_case(self.image.parent,"x","y",sources=[self.image])
        original = self.c.root/"runs"
        original.rename(self.c.root/"changed")
        original.mkdir()
        with self.assertRaises(ValueError):
            self.c.page()
