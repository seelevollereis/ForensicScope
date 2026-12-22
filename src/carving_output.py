"""A private carving batch with verified files and one no-replace publication."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from time import perf_counter_ns

if __package__:
    from .evidence import CHUNK_SIZE
    from .recovery_output import output_root
else:
    from evidence import CHUNK_SIZE
    from recovery_output import output_root


def _identity(path):
    st = path.stat(follow_symlinks=False)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


class CarvingOutput:
    def __init__(self, folder, plan):
        self.source = plan.baseline.path
        self.source_size = plan.baseline.size
        self.encoded_rows = None
        self.root = output_root(folder, self.source)
        self.target = self.root / ("run_" + plan.run_id)
        self.stage = Path(mkdtemp(dir=self.root, prefix=".pending_carving_"))
        self.identity = _identity(self.stage)[:2]
        self.published = None
        self.files = []
        self.checked = {}
        self.owned = set()
        self.times = dict(write=0, readback=0, output_hash=0)

    def _check_directory(self):
        if self.published or _identity(self.stage)[:2] != self.identity or self.stage.resolve() != self.stage:
            raise OSError("The private output directory has changed.")

    def write(self, row, data, poll):
        self._check_directory()
        fmt = row["format"].lower()
        name = f"{fmt}_{row['start']:08x}.{fmt}"
        dest = self.stage / name
        ranges = row.get("source_ranges", [[row["start"], row["end"]]])
        if "source_ranges" in row:
            if (len(ranges) not in (1, 2)
                    or any(not 0 <= a < b <= self.source_size for a, b in ranges)
                    or ranges[0][0] != row["start"] or ranges[-1][1] != row["end"]):
                raise ValueError("Invalid source ranges.")
            if len(ranges) == 2:
                (h, x), (y, t) = ranges
                if not (x < y or t <= h):
                    raise ValueError("Invalid or overlapping PNG fragments.")
        if (not len(data) or len(data) != sum(b-a for a, b in ranges)
                or row.get("length", len(data)) != len(data)):
            raise ValueError("Inconsistent output length.")
        digest = hashlib.sha256()
        t = perf_counter_ns()
        with dest.open("xb") as f:
            self.owned.add(dest)
            for i in range(0, len(data), CHUNK_SIZE):
                poll()
                part = data[i:i + CHUNK_SIZE]
                if f.write(part) != len(part):
                    raise OSError("Short write to a candidate.")
                self.times["write"] += perf_counter_ns() - t
                t = perf_counter_ns()
                digest.update(part)
                self.times["output_hash"] += perf_counter_ns() - t
                t = perf_counter_ns()
        self.times["write"] += perf_counter_ns() - t
        self.files.append({"name": name, "size": len(data), "sha256": digest.hexdigest(),
                           "candidate_id": row["id"], "source_ranges": [list(r) for r in ranges]})

    def verify(self, poll):
        self._check_directory()
        for entry in self.files:
            poll()
            dest = self.stage / entry["name"]
            before = _identity(dest)
            if dest.is_symlink() or before[2] != entry["size"]:
                raise OSError("Staged file changed before read-back.")
            digest = hashlib.sha256()
            count = 0
            t = perf_counter_ns()
            with dest.open("rb") as f:
                while True:
                    poll()
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > entry["size"]:
                        raise OSError("Staged file grew during read-back.")
                    self.times["readback"] += perf_counter_ns() - t
                    t = perf_counter_ns()
                    digest.update(chunk)
                    self.times["output_hash"] += perf_counter_ns() - t
                    t = perf_counter_ns()
            self.times["readback"] += perf_counter_ns() - t
            if (count != entry["size"] or digest.hexdigest() != entry["sha256"]
                    or _identity(dest) != before):
                raise OSError("Staged length or SHA-256 read-back failed.")
            self.checked[dest] = before

    def _discard(self):
        self._check_directory()
        for path in self.owned.copy():
            path.unlink(missing_ok=True)
            self.owned.remove(path)

    def abandon(self):
        if self.published is None:
            self._discard()
            self.stage.rmdir()

    def prepare_rows(self, rows):
        """Serialize the immutable attempt histories off the GUI thread."""
        self.encoded_rows = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))

    def publish(self, report):
        self._check_directory()
        if report["outputs"]:
            if report["outputs"] != self.files or len(self.checked) != len(self.files):
                raise OSError("Unverified batch.")
        else:
            self._discard()
        manifest = self.stage / "run.json"
        with manifest.open("x", encoding="utf-8") as f:
            self.owned.add(manifest)
            if self.encoded_rows is None:
                json.dump(report, f, ensure_ascii=False, indent=2)
            else:
                # Only the final decision and committed file list can still change.
                metadata = {k: v for k, v in report.items() if k != "candidates"}
                f.write(json.dumps(metadata, ensure_ascii=False, indent=2)[:-1].rstrip())
                f.write(',\n  "candidates": ')
                f.write(self.encoded_rows)
                f.write("\n}")
            f.write("\n")
        if set(self.stage.iterdir()) != self.owned:
            raise OSError("Unexpected file in the private output directory.")
        if report["outputs"] and any(_identity(p) != stamp for p, stamp in self.checked.items()):
            raise OSError("A staged candidate changed before commit.")
        if os.path.lexists(self.target):
            raise FileExistsError(f"Existing run preserved: {self.target}")
        # Windows rename fails on an existing target. The staging directory is a sibling.
        self.stage.rename(self.target)
        self.published = self.target
