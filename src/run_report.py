"""Build an export from a finalized analysis. No file access, Qt, or case lookup."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
import re
from uuid import uuid4


SCHEMA = "forensicscope.run-report/1"
SUCCESS = {"Extracted", "Completed"}
OTHER = {"Rejected", "Failed", "Incomplete", "Cancelled"}


@dataclass(frozen=True)
class Analysis:
    # After finalize the worker, result views and exporter only read this graph.
    record: dict
    image_path: Path
    folder: Path | None
    warning: str = ""
    binding: dict | None = None
    protected: tuple[Path, ...] = ()

    @property
    def method(self):
        if "entry" in self.record:
            return "F4 FAT32 deleted-file recovery"
        return self.record["method"]


@dataclass(frozen=True)
class ReportRequest:
    analysis: Analysis
    reference: str = ""
    prepared_by: str = ""
    selection: tuple[int, int] | None = None
    export_id: str = field(default_factory=lambda: uuid4().hex)
    exported_utc: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))


def _require(ok, name):
    if not ok:
        raise ValueError(f"Inconsistent run field: {name}")


def _pick(obj, *names):
    return {k: obj[k] for k in names}


def _digest(value, name):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value), name)


def _image(r, binding):
    img = r["image"]
    _digest(img["baseline_sha256"], "image.baseline_sha256")
    state = img["verification"]
    if state in ("Match", "Mismatch"):
        _digest(img["sha256"], "image.sha256")
        _require(type(img["size_read"]) is int and img["size_read"] == img["bytes_read"],
                 "image.size_read")
        equal = (img["size"] == img["size_read"]
                 and img["baseline_sha256"].lower() == img["sha256"].lower())
        _require(equal == (state == "Match"), "image.verification")
    else:
        _require(state in ("Not started", "Not verified"), "image.verification")
        _require(img["size_read"] is None and img["sha256"] is None, "image.unverified digest")
    return dict(img, image_id=binding.get("image_id"))


def _inspect(rows, selection, poll):
    index = {}
    for row in rows:
        poll()
        key = row["id"]
        _require(key not in index, "candidates.id")
        index[key] = row
    if selection is None:
        return index, None
    key, number = selection
    attempts = index.get(key, {}).get("trials", [])
    _require(1 <= number <= len(attempts) and attempts[number-1]["trial"] == number,
             "selected_trial")
    return index, dict(attempts[number-1], candidate_id=key)


def _artifact(r, out, number, index):
    label = f"outputs[{number-1}]"
    _digest(out["sha256"], label+".sha256")
    if "entry" in r:
        spans = [out["source_range"]]
        _require(out["size"] == r["declared_size"] and spans[0] == r["planned_range"],
                 label+".source_range")
        key = f"s{r['volume']['slot']}-e{r['entry']['range'][0]}"
        check, trial = r["status"], None
    else:
        spans, key = out["source_ranges"], out["candidate_id"]
        _require(key in index, label+".candidate_id")
        row = index[key]
        _require(row["length"] == out["size"], label+".size")
        _require(spans == row.get("source_ranges", [[row["start"], row["end"]]]),
                 label+".source_ranges")
        check, trial = row["status"], row.get("accepted_trial")
        if len(spans) == 2:
            _require(check == "Reassembled" and type(trial) is int and 1 <= trial <= len(row["trials"]),
                     label+".accepted_trial")
            accepted = row["trials"][trial-1]
            _require(accepted["trial"] == trial and accepted["source_ranges"] == spans
                     and accepted["status"] == "Structure checked", label+".accepted_trial")
        else:
            _require(check in ("Decoded", "Parsed", "Structure checked") and trial is None, label+".check")
    _require(len(spans) in (1, 2), label+".source_ranges")
    for span in spans:
        _require(isinstance(span, list) and len(span) == 2 and all(type(n) is int for n in span)
                 and 0 <= span[0] < span[1] <= r["image"]["size"], label+".source_ranges")
    if len(spans) == 2:
        (h, x), (y, t) = spans
        _require(x < y or t <= h, label+".overlap")
    _require(sum(b-a for a, b in spans) == out["size"], label+".size")
    return dict(artifact_id=number, candidate_id=key, check=check, accepted_trial=trial,
                source_ranges=spans, **_pick(out, "name", "size", "sha256"))


def _fragments(r, counts, findings, params, poll):
    f = r["fragments"]
    params["fragments"] = f["options"]
    counts.update(_pick(f, "pair_count", "continuous_checks", "trial_count", "png_checks"))
    _require(f["continuous_checks"] + f["trial_count"] == f["png_checks"], "fragments.png_checks")
    n = 0
    for row in r["candidates"]:
        trials = row.get("trials", [])
        _require(len(trials) == row.get("trial_count", 0), "candidates.trial_count")
        for j, trial in enumerate(trials, 1):
            if j % 128 == 1:
                poll()
            _require(trial["trial"] == j, "trials.trial")
        n += len(trials)
    _require(n == f["trial_count"], "fragments.trial_count")
    findings.update(_pick(f, "rejected_by_stage", "interrupted", "unchecked_heads"))
    findings["first_valid_only"] = True


def build_report(request, poll=lambda: None):
    """All presentation fields are fixed here, including an optional per-header trial."""
    poll()
    analysis = request.analysis
    r = analysis.record
    binding = analysis.binding or {}
    reference = request.reference.strip() or None
    case = dict(case_id=binding.get("case_id"), analyst=binding.get("analyst"),
                reference=binding.get("reference") if binding else reference,
                source="Bound to run" if binding else "Provided at export" if reference else "Not recorded")
    export = dict(export_id=request.export_id, exported_utc=request.exported_utc,
                  prepared_by=request.prepared_by.strip() or None,
                  record_source="Saved run" if analysis.folder else "Memory only",
                  warning=analysis.warning or None)
    run = dict(method=analysis.method, **_pick(r, "run_id", "started_utc", "ended_utc",
               "status", "failure_stage", "reason", "original_comparison"))
    _require(isinstance(run["run_id"], str) and run["run_id"].strip(), "run_id")
    _require(run["status"] in (SUCCESS | OTHER), "status")
    image = _image(r, binding)
    _require(type(r["output_count"]) is int and r["output_count"] == len(r["outputs"]), "output_count")
    _require(not r["outputs"] or (image["verification"] == "Match" and r["status"] in SUCCESS),
             "outputs.status")
    index, selected = _inspect(r.get("candidates", []), request.selection, poll)
    artifacts = []
    for i, out in enumerate(r["outputs"], 1):
        poll()
        artifacts.append(_artifact(r, out, i, index))
    counts = dict(output_count=len(artifacts), output_bytes=sum(a["size"] for a in artifacts),
                  hit_count=None, passed_count=None, pair_count=None, continuous_checks=None,
                  trial_count=None, png_checks=None)
    findings = dict(selected_trial=selected)
    if "entry" in r:
        params = _pick(r, "volume", "entry", "assumption", "first_cluster", "last_cluster",
                       "declared_size", "cluster_range_bytes")
        findings.update(_pick(r, "planned_range", "fat_checks", "scan_diagnostic", "output_error"))
    else:
        params = _pick(r, "scan_range", "bytes_searched", "formats", "limits")
        counts.update(_pick(r, "hit_count", "passed_count"))
        _require(r["hit_count"] == len(index), "hit_count")
        findings.update(_pick(r, "by_status", "global_stop"))
        if "fragments" in r:
            _fragments(r, counts, findings, params, poll)
            if selected:
                findings["contiguous_check"] = index[selected["candidate_id"]]["contiguous_check"]
    common = dict(export=export, case=case, run=run, image=image, parameters=params,
                  counts=counts, artifacts=artifacts, findings=findings)
    return dict(schema_version=SCHEMA, common=common, record=r)


def encode_report(report, poll=lambda: None):
    """Serialize incrementally so large candidate histories can be cancelled."""
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    data = bytearray()
    for i, part in enumerate(encoder.iterencode(report)):
        if i % 2048 == 0:
            poll()
        data.extend(part.encode("utf-8"))
    data.extend(b"\n")
    return data
