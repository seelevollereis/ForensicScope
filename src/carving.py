"""Contiguous carving and optional two-fragment PNG search in one source pass."""

from dataclasses import dataclass, field
from heapq import heappop, heappush, merge
from time import perf_counter_ns
from uuid import uuid4

if __package__:
    from .carving_checks import IEND, SIGNATURES, Limits, validate
    from .evidence import ImageDigest
    from .png_fragments import FragmentOptions, FragmentSearch, SearchLimit
else:
    from carving_checks import IEND, SIGNATURES, Limits, validate
    from evidence import ImageDigest
    from png_fragments import FragmentOptions, FragmentSearch, SearchLimit


@dataclass(frozen=True)
class CarvingPlan:
    baseline: ImageDigest
    formats: tuple[str, ...] = tuple(SIGNATURES)
    limits: Limits = Limits()
    fragments: FragmentOptions | None = None
    run_id: str = field(default_factory=lambda: uuid4().hex, init=False)

    def __post_init__(self):
        object.__setattr__(self, "formats", tuple(dict.fromkeys(self.formats)))
        if not self.formats or not set(self.formats) <= SIGNATURES.keys():
            raise ValueError("Choose at least one supported format.")
        if self.fragments is not None and "PNG" not in self.formats:
            raise ValueError("Two-fragment scanning requires PNG.")


def _hits(buf, offset, block_start, fmt, sig):
    # Only the block containing the final signature byte owns a hit.
    pos = max(0, block_start - offset - len(sig) + 1)
    while (pos := buf.find(sig, pos)) >= 0:
        yield offset + pos, fmt
        pos += 1


class CarvingScan:
    def __init__(self, plan, stage, poll, progress=lambda count: None):
        self.plan, self.stage, self.poll = plan, stage, poll
        self.limits = plan.limits
        self.size = plan.baseline.size
        self.progress = progress
        self.fragments = (FragmentSearch(plan.fragments, self.size, self.limits, poll)
                          if plan.fragments else None)
        self.history = max(11, plan.fragments.extent - 1) if plan.fragments else 11
        self.buffer = bytearray()
        self.base = self.searched = self.peak_window = 0
        self.pending = []
        self.rows = []
        self.stop = None
        self.passed = self.total = 0
        self.hints = {"headers": [], "ends": [], "header_count": 0, "end_count": 0,
                      "clipped": False}
        self.locate_ns = self.validate_ns = 0
        self.patterns = {fmt: SIGNATURES[fmt] for fmt in plan.formats}
        if "PNG" in self.patterns:
            self.patterns["IEND"] = IEND

    def _hint(self, kind, offset):
        self.hints[kind + "_count"] += 1
        values = self.hints[kind + "s"]
        if len(values) < self.limits.hints:
            values.append(offset)
        else:
            self.hints["clipped"] = True
            if self.fragments:
                raise SearchLimit("PNG hint limit", offset, kind=kind)

    def _locate(self, offset, end):
        streams = [_hits(self.buffer, self.base, offset, fmt, sig)
                   for fmt, sig in self.patterns.items()]
        for start, fmt in merge(*streams):
            self.poll()
            if fmt == "IEND":
                self._hint("end", start + len(IEND))
                continue
            if fmt == "PNG":
                self._hint("header", start)
            if len(self.rows) >= self.limits.candidates:
                self.stop = {"reason": "Candidate count limit", "offset": start, "format": fmt}
                self.searched = max(offset, start + len(SIGNATURES[fmt]))
                return
            row = {"id": len(self.rows) + 1, "format": fmt, "start": start,
                   "signature": SIGNATURES[fmt].hex(" ").upper(), "stage": "Signature hit",
                   "status": "Not checked", "reason": None, "length": None, "end": None,
                   "overlaps": []}
            self.rows.append(row)
            heappush(self.pending, (start, row["id"]))
        self.searched = end

    def consume(self, offset, block):
        if self.stop:
            return
        self.poll()
        if offset != self.searched or offset + len(block) > self.size:
            raise ValueError("Nonsequential carving input.")
        heads, ends = self.hints["headers"], self.hints["ends"]
        h0, t0 = len(heads), len(ends)
        t = perf_counter_ns()
        self.buffer.extend(block)
        self.peak_window = max(self.peak_window, len(self.buffer))
        try:
            self._locate(offset, offset + len(block))
        except SearchLimit as exc:
            self.stop = exc.stop
            end = self.stop["offset"] + (8 if self.stop["kind"] == "header" else 0)
            self.searched = max(offset, end)
        finally:
            self.locate_ns += perf_counter_ns() - t
        if self.fragments and not self.stop:
            try:
                self.fragments.collect(self.buffer, self.base, heads[h0:], ends[t0:])
            except SearchLimit as exc:
                self.stop = exc.stop
        if not self.stop:
            self._drain(False)
        # A tail can finish one byte into the next block, before we know any head.
        cut = self.searched - self.history
        if self.pending:
            cut = min(cut, self.pending[0][0])
        if cut > self.base:
            del self.buffer[:cut - self.base]
            self.base = cut

    def _drain(self, eof):
        while self.pending and not self.stop:
            self.poll()
            start, number = self.pending[0]
            end = start + self.limits.length + 2
            if not eof and self.searched < end:
                break
            heappop(self.pending)
            row = self.rows[number - 1]
            with memoryview(self.buffer)[start - self.base:end - self.base] as view:
                t = perf_counter_ns()
                result = validate(row["format"], view, start=start, limits=self.limits,
                                  eof=start + len(view) == self.size, poll=self.poll)
                self.validate_ns += perf_counter_ns() - t
                row.update(result)
                if self.fragments and row["format"] == "PNG":
                    self.fragments.continuous_result(row, result)
                if row["length"] is None:
                    continue
                with view[:row["length"]] as part:
                    self._accept(row, part)

    def _accept(self, row, data):
        self.passed += 1
        self.total += row["length"]
        if self.passed > self.limits.files or self.total > self.limits.total:
            reason = "Output count limit" if self.passed > self.limits.files else "Output byte limit"
            self.stop = {"reason": reason, "offset": row["start"], "format": row["format"]}
            return
        self.poll()
        self.stage(row, data)

    def release(self):
        if self.fragments:
            self.fragments.clear()

    def finish(self):
        try:
            if not self.stop:
                if self.searched != self.size:
                    raise ValueError("Incomplete carving input.")
                self._drain(True)
            self.buffer.clear()
            # All pending lookups by discovery ID have finished.
            self.rows.sort(key=lambda r: r["start"])
            if self.fragments and not self.stop:
                for row in self.rows:
                    if row.get("fragment_status") != "Pending":
                        continue
                    self.poll()
                    self.progress(self.fragments.trials)
                    data = self.fragments.search(row, self.progress)
                    if data is not None:
                        self._accept(row, data)
                        if self.stop:
                            break
        except SearchLimit as exc:
            self.stop = exc.stop
        finally:
            self.release()
        self._overlaps()

    def _overlaps(self):
        # Sweep physical segments, preserving logical order in the actual records.
        indexed = {r["id"]: r for r in self.rows if r["length"] is not None}
        spans = [(a, b, i) for i, r in indexed.items()
                 for a, b in r.get("source_ranges", [[r["start"], r["end"]]])]
        active = []
        for left, right, i in sorted(spans):
            active = [(end, k) for end, k in active if end > left]
            for _, k in active:
                if i != k and k not in indexed[i]["overlaps"]:
                    indexed[i]["overlaps"].append(k)
                    indexed[k]["overlaps"].append(i)
            active.append((right, i))
