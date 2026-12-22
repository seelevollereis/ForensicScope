"""T7 in a single F6 build. Only the driver knows the expected bytes and layout."""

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
from zipfile import ZipFile

from src.carving import CarvingPlan
from src.evidence import CHUNK_SIZE
from src.png_fragments import FragmentOptions, boundaries
from src.worker import CarvingWorker
from .benchmark_carving import PROJECT, cpu, read_digest
from .carving_samples import A3, member, original


PHASES = ("read", "locate", "collect", "validate", "join", "join_validate")


def measure(plan, dest, reference, ranges, trials):
    start = perf_counter_ns()
    job = CarvingWorker(plan, dest)
    job.run()
    r = job.finalize(True)
    elapsed = perf_counter_ns() - start
    # All I/O below is independent of the measurement.
    source = plan.baseline
    after = read_digest(source.path)
    assert source.sha256 == r["image"]["sha256"] == after.sha256
    assert source.size == after.size == r["bytes_searched"] == r["image"]["bytes_read"]
    assert r["status"] == "Completed" and r["image"]["verification"] == "Match", r["reason"]
    assert r["original_comparison"] == "Not performed"
    folder = job.output.published
    assert json.loads((folder/"run.json").read_text(encoding="utf-8")) == r
    assert r["hit_count"] == 1 and r["passed_count"] == r["output_count"] == int(bool(ranges))
    c, = r["candidates"]
    f = r["fragments"]
    assert f["continuous_checks"] == 1 and f["trial_count"] == c["trial_count"] == trials
    assert f["pair_count"] == int(trials > 0) and f["png_checks"] == 1 + trials
    assert not f["interrupted"] and not f["unchecked_heads"]
    digest = None
    if ranges:
        item, = r["outputs"]
        assert item["source_ranges"] == ranges and c["accepted_trial"] == (trials or None)
        data = (folder/item["name"]).read_bytes()
        pieces = []
        with source.path.open("rb") as stream:
            for a, b in item["source_ranges"]:
                stream.seek(a)
                pieces.append(stream.read(b-a))
        assert b"".join(pieces) == data == reference and len(data) == item["size"]
        digest = sha256(data).hexdigest()
        assert digest == item["sha256"]
    else:
        assert c["fragment_status"] == "Exhausted" and c["accepted_trial"] is None
        assert {p.name for p in folder.iterdir()} == {"run.json"}
    times = dict(r["timings_ns"], commit=job.commit_ns)
    scan = sum(times[k] for k in PHASES)
    assert 0 < scan <= elapsed
    return {"run_id": plan.run_id, "started_utc": r["started_utc"], "image_bytes": source.size,
            "input_sha256": source.sha256, "after_sha256": after.sha256, "verification": "Match",
            "source_ranges": ranges, "png_sha256": digest, "three_way_identical": True if ranges else None,
            "pair_count": f["pair_count"], "continuous_checks": f["continuous_checks"],
            "trial_count": f["trial_count"], "png_checks": f["png_checks"], "output_count": r["output_count"],
            "rejections": f["rejected_by_stage"], "peak_cache_bytes": f["peak_cache_bytes"],
            "peak_window_bytes": r["peak_window_bytes"], "timings_ns": times, "scan_ns": scan,
            "elapsed_ns": elapsed, "mib_per_second": (source.size/(1 << 20))*1e9/scan}, r["software"]


def quartiles(rows):
    fields = ("scan_ns", "elapsed_ns", "mib_per_second")
    values = {k: [row[k] for row in rows] for k in fields}
    for stage in rows[0]["timings_ns"]:
        values[stage+"_ns"] = [row["timings_ns"][stage] for row in rows]
    return {k: dict(zip(("q1", "median", "q3"), quantiles(v, n=4, method="inclusive")))
            for k, v in values.items()}


def gaps(evidence, dest, ref):
    results = []
    with ZipFile(A3) as z:
        for g in (1, 3, 7, 15):
            for kind in ("first_match", "exhausted"):
                name = f"gap_{g}_{kind}.dd"
                path, = [n for n in z.namelist() if n.split("/")[-1] == name]
                src = evidence/name
                src.write_bytes(z.read(path))
                plan = CarvingPlan(read_digest(src), fragments=FragmentOptions())
                full = (g+3)*(g+2)//2
                trials = 2*g+2 if kind == "first_match" else full
                y = 3072+512*g
                spans = [[2048, 3072], [y, y+1024]] if kind == "first_match" else []
                row, _ = measure(plan, dest, ref, spans, trials)
                row.update(gap=g, variant=kind, possible=full, expected=trials)
                results.append(row)
                print(name, "joins", row["trial_count"], "checks", row["png_checks"], flush=True)
    return results


def benchmark():
    ref = original("PNG")
    record = {"cpu": cpu(), "logical_cpus": os.cpu_count(), "os": platform.platform(),
              "clock": "perf_counter_ns", "input": "8192-byte DD with zero suffix",
              "block_bytes": CHUNK_SIZE, "cache": "warm, no flush, baseline and independent post-read",
              "order": "Within each size, alternate the first layout of each pair. Odd rounds start reversed.",
              "warmups": 1, "repetitions": 10, "reference_sha256": sha256(ref).hexdigest(),
              "throughput": "image MiB / seconds(" + " + ".join(PHASES) + ")",
              "elapsed": "worker creation through publication, excluding setup and comparison",
              "quartiles": "statistics.quantiles(n=4, method='inclusive'), warmups excluded",
              "samples": [], "summary": {}}
    with TemporaryDirectory(dir=PROJECT/"tests", prefix="T7F6_") as tmp:
        evidence, dest = Path(tmp)/"source", Path(tmp)/"runs"
        evidence.mkdir()
        dest.mkdir()
        options = FragmentOptions()
        for mib in (8, 32, 64):
            configurations = []
            for layout, spans, trials in (("contiguous", [[2048, 4096]], 0),
                                          ("reversed", [[4608, 5632], [2048, 3072]], 11)):
                src = evidence/f"{layout}_{mib}.dd"
                seed = member(A3, layout+".dd")
                assert len(seed) == 8192
                with src.open("xb") as stream:
                    stream.write(seed)
                    stream.truncate(mib << 20)
                baseline = read_digest(src)
                configurations.append((layout, baseline, spans, trials))
            groups = {label: [] for label, *_ in configurations}
            for i in range(11):
                order = configurations[::-1] if i % 2 else configurations
                for layout, baseline, spans, trials in order:
                    plan = CarvingPlan(baseline, fragments=options)
                    sample, version = measure(plan, dest, ref, spans, trials)
                    sample.update(mib=mib, layout=layout, iteration=i, warmup=i == 0)
                    record["samples"].append(sample)
                    if i:
                        groups[layout].append(sample)
            for layout, baseline, _, _ in configurations:
                if layout == "reversed":
                    space = [sum(1 for _ in boundaries(4608, 3072, size, options, plan.limits.length))
                             for size in (len(seed), baseline.size)]
                    assert space == [42, 384]
                    record["reverse_combinations"] = {"original": space[0], "padded": space[1]}
                record.update(software=version, limits=asdict(plan.limits), formats=plan.formats,
                              fragments=asdict(options))
                stats = quartiles(groups[layout])
                record["summary"][f"{layout}_{mib}"] = stats
                print(layout, mib, "MiB", stats["mib_per_second"], flush=True)
        record["gaps"] = gaps(evidence, dest, ref)
    assert len(record["samples"]) == 66 and len(record["gaps"]) == 8
    path = PROJECT.parent/("ForensicScope_Step06_T7_"+uuid4().hex+".json")
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    print(path.name)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable independent assertions with -O.")
    benchmark()
