"""Small, privately generated analysis runs for F7 tests. No course data needed."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.carving import CarvingPlan
from src.evidence import ImageDigest
from src.png_fragments import FragmentOptions
from src.run_report import Analysis, ReportRequest
from src.worker import RecoveryWorker, CarvingWorker
from tests.carving_samples import png
from tests.test_recovery import volume
from tests.test_png_fragments_scan import payload, layout


def full_search_image():
    """Four headers and one damaged low tail, 64 x 64 joins per header."""
    data = payload(65536)
    tail = bytearray(data[32768:])
    tail[1] ^= 1
    return bytes(tail) + data[:32768]*4


def make_recovery(path, dest, planning_error=False):
    args = dict(size=513, first=10) if planning_error else dict(size=1025, root=8)
    d, data = volume(**args)
    path.write_bytes(data)
    digest = sha256(data).hexdigest()
    current = d.chain.layout
    current = replace(current, source=current.source._replace(sha256=digest))
    d = replace(d, chain=replace(d.chain, layout=current))
    base = ImageDigest(path, len(data), digest, "2026-12-19T00:00:00+00:00")
    return RecoveryWorker(base, d, d.records[0], dest)


def make_carving(path, dest, data, fragments=None):
    path.write_bytes(data)
    b = ImageDigest(path, len(data), sha256(data).hexdigest(), "2026-12-19T00:00:00+00:00")
    return CarvingWorker(CarvingPlan(b, ("PNG",), fragments=fragments), dest)


def finish(job):
    job.run()
    record = job.finalize(True)
    return Analysis(record, job.baseline.path, job.output.published if job.output else None, job.warning)


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(dir=Path(__file__).parent)))
        self.image = self.root/"source"/"记录 & A.dd"
        self.image.parent.mkdir()
        self.dest = self.root/"results"
        self.dest.mkdir()

    def carve(self, data=None, options=None):
        return finish(make_carving(self.image, self.dest, png() if data is None else data, options))

    def reversed(self):
        return self.carve(layout(payload()), FragmentOptions())

    def request(self):
        return ReportRequest(self.carve())
