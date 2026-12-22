"""Local, single-writer cases. Each operation owns its SQLite connection."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

if __package__:
    from .run_report import Analysis, ReportRequest, build_report
else:
    from run_report import Analysis, ReportRequest, build_report


APP_ID = 0x46534350
VERSION = 1
SCHEMA = (
    """CREATE TABLE cases(
        slot INTEGER PRIMARY KEY CHECK(slot=1), case_id TEXT UNIQUE NOT NULL,
        reference TEXT NOT NULL, analyst TEXT NOT NULL, description TEXT, created_utc TEXT NOT NULL)""",
    """CREATE TABLE images(
        image_id TEXT PRIMARY KEY NOT NULL, case_id TEXT NOT NULL REFERENCES cases(case_id),
        selected_path TEXT NOT NULL, resolved_path TEXT NOT NULL, size INTEGER NOT NULL CHECK(size>0),
        baseline_sha256 TEXT NOT NULL, registered_utc TEXT NOT NULL,
        UNIQUE(case_id,selected_path,resolved_path,size,baseline_sha256))""",
    """CREATE TABLE runs(
        run_id TEXT PRIMARY KEY NOT NULL, image_id TEXT NOT NULL REFERENCES images(image_id),
        history_state TEXT NOT NULL CHECK(history_state IN ('Pending','Final')),
        started_utc TEXT NOT NULL, ended_utc TEXT, method TEXT, verification TEXT, status TEXT,
        failure_stage TEXT, reason TEXT, output_count INTEGER CHECK(output_count>=0),
        source TEXT, warning TEXT, folder TEXT, history_note TEXT)""",
    """CREATE TABLE run_records(
        run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(run_id),
        record_utf8 BLOB NOT NULL, record_sha256 TEXT NOT NULL)""",
    "CREATE INDEX run_time ON runs(started_utc DESC,run_id DESC)",
    "CREATE INDEX image_time ON runs(image_id,started_utc DESC,run_id DESC)",
)
COLUMNS = ("ended_utc", "method", "verification", "status", "failure_stage", "reason",
           "output_count", "source", "warning", "folder")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def utc():
    return datetime.now(UTC).isoformat()


def check_id(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value), "Invalid identifier.")
    return value


def fields(reference, analyst, description):
    values = (reference, analyst, description or "")
    require(all(isinstance(x, str) and "\0" not in x for x in values),
            "Case fields must be plain text without NUL.")
    require(reference.strip() and analyst.strip(), "Enter the case reference and analyst.")
    return reference.strip(), analyst.strip(), values[2].strip() or None


def linked(p):
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def identity(p):
    stat = p.stat(follow_symlinks=False)
    return stat.st_dev, stat.st_ino


def guard_image(root, path):
    """Keep both sides of an image alias separate from the case tree."""
    absolute = Path(path).absolute()
    for source in {absolute.parent, absolute.parent.resolve(), absolute.resolve().parent}:
        require(not (root.is_relative_to(source) or source.is_relative_to(root)),
                "Choose an image directory separate from the case directory.")


def location(folder, sources, creating=False):
    raw = Path(folder).absolute()
    root = raw.resolve(strict=True)
    require(root.is_dir() and not root.drive.startswith("\\\\") and not linked(raw),
            "Select a local directory, not a directory link.")
    for p in (raw, root):
        for a in (p, *p.parents):
            name = a.name.lower()
            require(not (re.fullmatch("(run|export)_[0-9a-f]{32}", name)
                         or name.startswith(".pending_") or (a/"run.json").is_file()
                         or (a/"report.json").is_file()
                         or ((creating or a != p) and (a/"case.sqlite3").exists())),
                    "Choose a folder outside case, analysis, export and staging directories.")
    for source in sources:
        for p in (raw, root):
            if creating:
                # A new sibling of an evidence folder may share its parent.
                require(not p.is_relative_to(Path(source).absolute().parent)
                        and not p.is_relative_to(Path(source).resolve().parent),
                        "Cannot create a case in the evidence directory.")
            else:
                guard_image(p, source)
    return root


def _paths(root):
    return (root, root/"case.sqlite3", root/"runs", root/"exports", root/".writer")


def seal(root):
    paths = _paths(root)
    for i, path in enumerate(paths):
        require(not linked(path) and path.resolve(strict=True) == path,
                "Case directory or file was redirected.")
        if i in (1, 4):
            require(path.is_file() and path.stat().st_nlink == 1, "Invalid case file.")
        else:
            require(path.is_dir(), "Missing case directory.")
    for suffix in ("-journal", "-shm", "-wal"):
        side = root/("case.sqlite3"+suffix)
        if os.path.lexists(side):
            require(not linked(side) and side.is_file() and side.stat().st_nlink == 1,
                    "Unsafe database side file.")
    return tuple(identity(p) for p in paths)


def _lock(path):
    # Advisory lock on one existing byte. OS exit releases it, including after a crash.
    fp = path.open("r+b", buffering=0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        fp.close()
        raise OSError("Case is already in use or cannot be locked.") from e
    return fp


@contextmanager
def _database(root, mode):
    uri = (root/"case.sqlite3").as_uri()+"?mode="+mode
    con = sqlite3.connect(uri, uri=True, timeout=0.45, isolation_level=None)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("PRAGMA temp_store=MEMORY")
        if mode == "rw":
            con.execute("BEGIN IMMEDIATE")
        yield con
        if mode == "rw":
            con.commit()
    finally:
        con.close()  # also rolls back an unfinished write


def _metadata(con, root, full=False):
    require(con.execute("PRAGMA application_id").fetchone()[0] == APP_ID
            and con.execute("PRAGMA user_version").fetchone()[0] == VERSION,
            "Unsupported case database or version.")
    ddl = {r[0] for r in con.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")}
    require(ddl == set(SCHEMA), "Incompatible case schema.")
    rows = con.execute("SELECT * FROM cases LIMIT 2").fetchall()
    require(len(rows) == 1 and rows[0]["slot"] == 1, "Invalid case metadata.")
    row = rows[0]
    require(root.name == "case_"+check_id(row["case_id"]), "Case identifier mismatch.")
    fields(row["reference"], row["analyst"], row["description"])
    if full:
        require(con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                and not con.execute("PRAGMA foreign_key_check").fetchone(), "Case integrity check failed.")
    return dict(row)


@dataclass(frozen=True)
class Case:
    root: Path
    info: dict
    ids: tuple
    lock: object

    @property
    def id(self):
        return self.info["case_id"]

    def check(self):
        require(not self.lock.closed and seal(self.root) == self.ids, "Case closed or replaced.")

    def close(self):
        self.lock.close()

    @contextmanager
    def connection(self, write=False):
        self.check()
        with _database(self.root, "rw" if write else "ro") as db:
            require(_metadata(db, self.root) == self.info, "Case identity changed.")
            yield db
            self.check()

    def binding(self, image_id):
        return dict(case_id=self.id, image_id=check_id(image_id),
                    reference=self.info["reference"], analyst=self.info["analyst"])

    def register(self, baseline):
        self.check()
        path = Path(baseline.path).absolute()
        guard_image(self.root, path)
        require(baseline.size > 0 and re.fullmatch("[a-f0-9]{64}", baseline.sha256),
                "A stable image baseline is required.")
        key = (self.id, str(path), str(path.resolve(strict=True)), baseline.size, baseline.sha256)
        with self.connection(True) as db:
            row = db.execute("""SELECT image_id FROM images WHERE case_id=? AND selected_path=?
                AND resolved_path=? AND size=? AND baseline_sha256=?""", key).fetchone()
            if row:
                return check_id(row[0])
            image_id = uuid4().hex
            db.execute("INSERT INTO images VALUES(?,?,?,?,?,?,?)", (image_id, *key, utc()))
            return image_id

    def reserve(self, image_id, run_id, started, baseline):
        guard_image(self.root, baseline.path)
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM images WHERE image_id=? AND case_id=?",
                             (check_id(image_id), self.id)).fetchone()
            require(row and row["selected_path"] == str(Path(baseline.path).absolute())
                    and row["resolved_path"] == str(Path(baseline.path).resolve())
                    and (row["size"], row["baseline_sha256"]) == (baseline.size, baseline.sha256),
                    "Image registration changed.")
            db.execute("""INSERT INTO runs(run_id,image_id,history_state,started_utc)
                          VALUES(?,?,'Pending',?)""", (check_id(run_id), image_id, started))

    def not_started(self, run_id, note):
        with self.connection(True) as db:
            db.execute("UPDATE runs SET history_note=? WHERE run_id=? AND history_state='Pending'",
                       (note, check_id(run_id)))

    def _values(self, a):
        r = a.record
        folder = None
        if a.folder is not None:
            folder = "runs/run_"+check_id(r["run_id"])
            require(Path(a.folder) == self.root/folder, "Unexpected analysis directory.")
        return (r["ended_utc"], a.method, r["image"]["verification"], r["status"],
                r["failure_stage"], r["reason"], r["output_count"],
                "Saved run" if folder else "Memory only", a.warning or None, folder)

    def _validate(self, row, a):
        r = a.record
        image = r["image"]
        require(a.binding == self.binding(row["image_id"]) and row["case_id"] == self.id
                and r["run_id"] == row["run_id"] and r["started_utc"] == row["started_utc"]
                and Path(row["selected_path"]) == a.image_path
                and image["name"] == a.image_path.name
                and (image["size"], image["baseline_sha256"]) == (row["size"], row["baseline_sha256"]),
                "Record does not match the registered run.")
        require(all(Path(row[k]).is_absolute() and not Path(row[k]).drive.startswith("\\\\")
                    for k in ("selected_path", "resolved_path")), "Invalid stored image path.")
        for o in r["outputs"]:
            require(Path(o["name"]).name == o["name"] and o["name"] not in ("", ".", "..")
                    and ":" not in o["name"], "Invalid output name.")
        build_report(ReportRequest(a))  # reuses range, digest, count and candidate checks

    def _row(self, db, run_id):
        row = db.execute("""SELECT r.*,i.case_id,i.selected_path,i.resolved_path,i.size,i.baseline_sha256
            FROM runs r JOIN images i USING(image_id) WHERE run_id=?""", (check_id(run_id),)).fetchone()
        require(row and row["case_id"] == self.id, "Unknown case run.")
        return row

    def save(self, analysis):
        """Retry the same frozen input. Never attempt to republish the analysis."""
        a = analysis
        rid = check_id(a.record["run_id"])
        with self.connection() as db:
            row = self._row(db, rid)
        self._validate(row, a)
        values = self._values(a)
        data = json.dumps(a.record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        digest = sha256(data).hexdigest()
        with self.connection(True) as db:
            current = self._row(db, rid)
            require(tuple(row[k] for k in ("image_id", "started_utc", "selected_path", "resolved_path",
                                           "size", "baseline_sha256")) ==
                    tuple(current[k] for k in ("image_id", "started_utc", "selected_path", "resolved_path",
                                               "size", "baseline_sha256")), "Run changed.")
            if current["history_state"] == "Pending":
                assignments = ",".join(k+"=?" for k in COLUMNS)
                changed = db.execute(f"""UPDATE runs SET {assignments},history_state='Final',history_note=NULL
                    WHERE run_id=? AND image_id=? AND history_state='Pending'""",
                                     (*values, rid, a.binding["image_id"])).rowcount
                require(changed == 1, "Run reservation changed.")
                db.execute("INSERT INTO run_records VALUES(?,?,?)", (rid, data, digest))
            else:
                self._confirm(db, rid, values, data, digest)
        with self.connection() as db:
            self._confirm(db, rid, values, data, digest)
        return digest

    def _confirm(self, db, rid, values, data, digest):
        row = self._row(db, rid)
        body = db.execute("SELECT record_utf8,record_sha256 FROM run_records WHERE run_id=?", (rid,)).fetchone()
        require(row["history_state"] == "Final" and tuple(row[k] for k in COLUMNS) == values
                and body and tuple(body) == (data, digest), "Stored record conflicts with the final result.")

    def options(self):
        with self.connection() as db:
            images = [tuple(r) for r in db.execute("SELECT image_id,selected_path FROM images ORDER BY registered_utc")]
            methods = [r[0] for r in db.execute("SELECT DISTINCT method FROM runs WHERE method IS NOT NULL")]
            return images, methods

    def page(self, image_id=None, method=None, status=None, page=0):
        filters, args = ["i.case_id=?"], [self.id]
        for key, value in (("r.image_id", image_id), ("r.method", method), ("r.status", status)):
            if value:
                if key == "r.status" and value == "Unresolved":
                    filters.append("r.history_state='Pending'")
                else:
                    filters.append(key+"=?")
                    args.append(value)
        query = """SELECT r.run_id,r.image_id,r.started_utc,r.method,r.verification,r.status,
                   r.output_count,r.history_state,r.history_note,i.selected_path
                   FROM runs r JOIN images i USING(image_id) WHERE """+" AND ".join(filters)
        with self.connection() as db:
            rows = db.execute(query+" ORDER BY r.started_utc DESC,r.run_id DESC LIMIT 51 OFFSET ?",
                              (*args, max(0, page)*50)).fetchall()
            return [dict(r) for r in rows[:50]], len(rows)>50

    def detail(self, run_id):
        with self.connection() as db:
            row = self._row(db, run_id)
            require(row["history_state"] == "Final", "Unresolved run.")
            body = db.execute("SELECT * FROM run_records WHERE run_id=?", (run_id,)).fetchone()
        require(body and isinstance(body["record_utf8"], bytes)
                and sha256(body["record_utf8"]).hexdigest() == body["record_sha256"], "Record digest mismatch.")
        r = json.loads(body["record_utf8"])
        require(json.dumps(r, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
                == body["record_utf8"], "Unexpected record encoding.")
        folder = None
        if row["folder"] is not None:
            require(row["folder"] == "runs/run_"+run_id, "Unsafe run path.")
            folder = self.root/"runs"/("run_"+run_id)
            require(not linked(folder) and folder.resolve() == folder, "Redirected run path.")
        path = Path(row["selected_path"])
        a = Analysis(r, path, folder, row["warning"] or "", self.binding(row["image_id"]),
                     (path.parent, Path(row["resolved_path"]).parent, self.root/"runs"))
        self._validate(row, a)
        require(self._values(a) == tuple(row[k] for k in COLUMNS), "Inconsistent run summary.")
        return a, body["record_sha256"]


def open_case(folder, sources=()):
    root = location(folder, sources)
    before = seal(root)
    with _database(root, "ro") as db:
        info = _metadata(db, root, True)
        for row in db.execute("SELECT selected_path,resolved_path FROM images"):
            for path in row:
                require(Path(path).is_absolute() and not Path(path).drive.startswith("\\\\"),
                        "Invalid image registration.")
                guard_image(root, path)
    require(seal(root) == before, "Case changed during open.")
    lock = _lock(root/".writer")
    try:
        case = Case(root, info, before, lock)
        with case.connection():
            pass
        return case
    except Exception:
        lock.close()
        raise


def new_case(parent, reference, analyst, description="", sources=(), *, preview_id=None):
    reference, analyst, description = fields(reference, analyst, description)
    base = location(parent, sources, True)
    cid = uuid4().hex if preview_id is None else check_id(preview_id)
    root = base/("case_"+cid)
    for path in sources:
        guard_image(root, path)
    root.mkdir()
    (root/"runs").mkdir()
    (root/"exports").mkdir()
    with (root/".writer").open("xb") as fp:
        fp.write(b"1")
    (root/"case.sqlite3").touch(exist_ok=False)
    ids = seal(root)
    with _database(root, "rw") as db:
        db.execute(f"PRAGMA application_id={APP_ID}")
        db.execute(f"PRAGMA user_version={VERSION}")
        for ddl in SCHEMA:
            db.execute(ddl)
        db.execute("INSERT INTO cases VALUES(1,?,?,?,?,?)", (cid, reference, analyst, description, utc()))
        require(seal(root) == ids, "New case changed during creation.")
    return open_case(root, sources)
