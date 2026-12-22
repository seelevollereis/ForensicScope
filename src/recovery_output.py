"""Stage one derived file outside the evidence directory. Never overwrite a run."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

if __package__:
    from .evidence import CHUNK_SIZE, ReadCancelled
else:
    from evidence import CHUNK_SIZE, ReadCancelled


def output_root(folder, image):
    """Check both the selected path and the actual image, including linked folders."""
    image = Path(image)
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Choose an existing output directory.")
    for forbidden in {image.parent.resolve(), image.resolve().parent}:
        if root.is_relative_to(forbidden) or any(
                os.path.samefile(parent, forbidden) for parent in (root, *root.parents)):
            raise ValueError("Choose a result folder outside the evidence directory.")
    return root


def candidate_name(slot, entry):
    suffix = {b"PDF": "pdf", b"PNG": "png", b"JPG": "jpg"}.get(
        entry.raw[8:11].upper(), "bin")
    return f"candidate_s{slot}_e{entry.offset}.{suffix}"


def _identity(path):
    s = path.stat(follow_symlinks=False)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


class RunOutput:
    def __init__(self, root, image, slot, entry, *, run_id=None):
        self.root = output_root(root, image)
        self.id = uuid4().hex if run_id is None else run_id
        if len(self.id) != 32 or any(c not in "0123456789abcdef" for c in self.id):
            raise ValueError("Invalid recovery run ID.")
        self.target = self.root / f"run_{self.id}"
        self.stage = Path(mkdtemp(dir=self.root, prefix=".pending_"))
        self.file = self.stage / candidate_name(slot, entry)
        self.manifest = self.stage / "run.json"
        self.handle = None
        self.bytes_written = 0
        self.digest = hashlib.sha256()
        self.verified = None
        self.published = None

    def write(self, data):
        if self.handle is None:
            self.handle = self.file.open("xb")
        if self.handle.write(data) != len(data):
            raise OSError("Short write to the staged candidate.")
        self.bytes_written += len(data)
        self.digest.update(data)

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            handle.close()

    def verify(self, length, cancelled):
        self.close()
        if length != self.bytes_written or length <= 0:
            raise OSError("Written length differs from the directory size.")
        before = _identity(self.file)
        digest, count = hashlib.sha256(), 0
        with self.file.open("rb") as source:
            while True:
                if cancelled():
                    raise ReadCancelled
                chunk = source.read(CHUNK_SIZE)
                if not chunk:
                    break
                count += len(chunk)
                if count > length:
                    raise OSError("The staged file grew during read-back.")
                digest.update(chunk)
        if (count != length or digest.digest() != self.digest.digest()
                or before != _identity(self.file)):
            raise OSError("Staged file failed the length or SHA-256 read-back check.")
        self.verified = before

    def discard(self):
        """Only touch paths allocated by this attempt, never a published directory."""
        if self.published is not None:
            return
        try:
            self.close()
        finally:
            self.verified = None
            self.file.unlink(missing_ok=True)
            self.manifest.unlink(missing_ok=True)

    def publish(self, report):
        """The caller serializes cancellation and this final rename on the UI thread."""
        if self.published is not None:
            raise RuntimeError("This run was already committed.")
        if report["outputs"]:
            if not self.verified or _identity(self.file) != self.verified:
                raise OSError("Staged file changed before commit.")
        else:
            self.discard()
        with self.manifest.open("x", encoding="utf-8") as dest:
            json.dump(report, dest, ensure_ascii=False, indent=2)
            dest.write("\n")
        if os.path.lexists(self.target):
            raise FileExistsError(f"Existing run preserved: {self.target}")
        # On Windows rename, unlike replace, fails if the destination already exists.
        self.stage.rename(self.target)
        self.published = self.target
        return self.target

    def abandon(self):
        if self.published is None:
            self.discard()
            self.stage.rmdir()
