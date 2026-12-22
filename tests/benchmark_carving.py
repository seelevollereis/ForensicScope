"""Reproducible F5 subset of T7. No UI, no cache flush, no fragmented reconstruction."""

from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from statistics import quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from uuid import uuid4

from src.carving import CarvingPlan
from src.evidence import CHUNK_SIZE, hash_image
from src.worker import CarvingWorker
from .carving_samples import A3, member, original


PROJECT = Path(__file__).resolve().parents[1]


def read_digest(path):
    return hash_image(path, cancelled=lambda: False, on_open=lambda _: None,
                      on_progress=lambda *args: None)


def cpu():
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return platform.processor() or platform.machine()


def benchmark():
    seed = member(A3, "contiguous.dd")
    record = {"cpu": cpu(), "logical_cpus": os.cpu_count(), "os": platform.platform(),
              "clock": "perf_counter_ns", "input": "contiguous.dd with zero suffix",
              "block_bytes": CHUNK_SIZE, "cache": "warm, no flush", "warmups": 1, "repetitions": 10,
              "throughput": "image MiB / seconds(read + locate + validate)",
              "elapsed": "worker creation through publication, excluding setup and comparison",
              "quartiles": "statistics.quantiles(n=4, method='inclusive')",
              "samples": [], "summary": {}}
    with TemporaryDirectory(dir=PROJECT/"tests", prefix="T7_") as tmp:
        evidence, output = Path(tmp)/"source", Path(tmp)/"runs"
        evidence.mkdir()
        output.mkdir()
        for mib in (8, 32, 64):
            src = evidence/f"contiguous_{mib}.dd"
            with src.open("xb") as f:
                f.write(seed)
                f.truncate(mib * 1048576)
            baseline = read_digest(src)
            measurements = []
            for i in range(11):
                plan = CarvingPlan(baseline)
                begin = perf_counter_ns()
                job = CarvingWorker(plan, output)
                job.run()
                r = job.finalize(True)
                elapsed = perf_counter_ns() - begin
                assert r["status"] == "Completed" and r["image"]["verification"] == "Match", r["reason"]
                assert r["hit_count"] == r["passed_count"] == r["output_count"] == 1
                item = r["outputs"][0]
                assert item["source_ranges"] == [[2048, 4096]]
                payload = (job.output.published/item["name"]).read_bytes()
                assert payload == original("PNG") and sha256(payload).hexdigest() == item["sha256"]
                assert r["bytes_searched"] == r["image"]["bytes_read"] == mib * 1048576
                assert r["peak_window_bytes"] <= plan.limits.length + CHUNK_SIZE + 13
                times = r["timings_ns"]
                scan = sum(times[k] for k in ("read", "locate", "validate"))
                row = {"mib": mib, "iteration": i, "warmup": i == 0, "run_id": plan.run_id,
                       "input_sha256": baseline.sha256, "png_sha256": item["sha256"], "identical": True,
                       "timings_ns": times, "scan_ns": scan, "elapsed_ns": elapsed,
                       "mib_per_second": mib * 1e9 / scan, "peak_window_bytes": r["peak_window_bytes"]}
                record["samples"].append(row)
                if i:
                    measurements.append(row)
            assert read_digest(src).sha256 == baseline.sha256
            record.update(software=r["software"], limits=asdict(plan.limits), formats=plan.formats)
            summary = {}
            for name in ("scan_ns", "elapsed_ns", "mib_per_second"):
                q = quantiles([r[name] for r in measurements], n=4, method="inclusive")
                summary[name] = dict(zip(("q1", "median", "q3"), q))
            record["summary"][mib] = summary
            print(mib, "MiB", summary["mib_per_second"], flush=True)
    path = PROJECT.parent/("ForensicScope_Step05_T7_"+uuid4().hex+".json")
    with path.open("x", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
        f.write("\n")
    print(path.name)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable output comparisons with -O.")
    benchmark()
