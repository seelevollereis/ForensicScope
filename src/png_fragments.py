"""Bounded, deterministic two-extent PNG joins. No input files or UI state."""

from collections import Counter
from dataclasses import asdict, dataclass
from time import perf_counter_ns

if __package__:
    from .carving_checks import IEND, MIB, validate
    from .evidence import ReadCancelled
else:
    from carving_checks import IEND, MIB, validate
    from evidence import ReadCancelled


WARNING = "First valid join. Other joins may also be valid."


@dataclass(frozen=True)
class FragmentOptions:
    block: int = 512
    max_blocks: int = 64
    cache_bytes: int = 64 * MIB
    max_pairs: int = 65536
    max_trials: int = 16384

    def __post_init__(self):
        if self.block < len(IEND) or any(type(n) is not int or n < 1 for n in vars(self).values()):
            raise ValueError("Invalid PNG fragment parameters.")

    @property
    def extent(self):
        return self.block * self.max_blocks


class SearchLimit(Exception):
    def __init__(self, reason, offset, **details):
        super().__init__(reason)
        self.stop = dict(reason=reason, offset=offset, format="PNG", **details)


def boundaries(h, t, size, options, length):
    """Generate (x, y) in logical search order, never an adjacent forward pair."""
    b, e = options.block, options.extent
    if h < 0 or h % b or not len(IEND) <= t <= size:
        return
    low = (max(0, t - e) + b - 1) // b * b
    high = t - len(IEND)
    for x in range(h + b, min(h + e, size, h + length - len(IEND)) + 1, b):
        # y >= t - (length - (x-h)). Round upward, respecting x < y in forward order.
        first = max(low, ((t - length + x - h + b - 1) // b) * b)
        if t > h:
            first = max(first, x + b)
        if first > high:
            break
        for y in range(first, high + 1, b):
            yield x, y


def map_range(ranges, left, right):
    """Map a nonempty logical field, splitting it if it straddles the join."""
    result = []
    cursor = 0
    for start, end in ranges:
        stop = cursor + end - start
        a, b = max(cursor, left), min(stop, right)
        if a < b:
            result.append([start + a - cursor, start + b - cursor])
        cursor = stop
    if not 0 <= left < right <= cursor:
        raise ValueError("Logical field outside the candidate.")
    return result


def check_join(data, ranges, limits, poll):
    """Preserve both logical and physical offsets, including a split CRC field."""
    r = validate("PNG", data, start=0, eof=True, limits=limits, poll=poll)
    info = r["details"]
    result = dict(status=r["status"], stage=r["stage"], reason=r["reason"],
                  consumed=r["consumed"], logical_error_offset=r["error_offset"],
                  physical_error_offset=None, details=info)
    if r["status"] == "Structure checked" and r["length"] != len(data):
        result.update(status="Boundary mismatch", stage="IEND", logical_error_offset=r["length"],
                      reason="IEND ended before the proposed join boundary.")
    if r["status"] == "Truncated":
        result["reason"] = f"Insufficient bytes for {r['stage']} in this join."
    p = result["logical_error_offset"]
    if p == len(data):
        result["exclusive_end"] = ranges[-1][1]
    elif p is not None:
        result["physical_error_offset"] = map_range(ranges, p, p + 1)[0][0]
    if "chunk_offset" in info:
        q = info.pop("chunk_offset")
        info["logical_chunk_offset"] = q
        info["physical_chunk_offset"] = map_range(ranges, q, q + 1)[0][0]
    if r["stage"] == "CRC":
        info["logical_crc_range"] = [p, p + 4]
        info["crc_source_ranges"] = map_range(ranges, p, p + 4)
    return result


class FragmentSearch:
    """Keep forward windows at aligned heads and backward windows at every intact tail."""

    def __init__(self, options, size, limits, poll):
        self.options, self.size, self.limits, self.poll = options, size, limits, poll
        self.heads = {}
        self.tails = {}
        self.pending = {}  # header offset -> number of already copied bytes
        self.reserved = self.peak = 0
        self.pairs = self.trials = self.contiguous = self.accepted = 0
        self.rejected = Counter()
        self.interrupted = 0
        self.collect_ns = self.join_ns = self.validate_ns = 0

    def _reserve(self, n, pos, kind):
        if self.reserved + n > self.options.cache_bytes:
            raise SearchLimit("Fragment cache limit", pos, window=kind,
                              reserved=self.reserved, requested=n)
        self.reserved += n
        self.peak = max(self.peak, self.reserved)

    def collect(self, buffer, base, new_heads, new_ends):
        """The caller retains E-1 history bytes in addition to its current block."""
        begin = perf_counter_ns()
        e = self.options.extent
        try:
            with memoryview(buffer) as view:
                for h in new_heads:
                    self.poll()
                    if h % self.options.block or h in self.heads:
                        continue
                    n = min(e, self.size - h)
                    self._reserve(n, h, "head")
                    self.heads[h] = bytearray(n)
                    self.pending[h] = 0
                for h, used in tuple(self.pending.items()):
                    self.poll()
                    dest = self.heads[h]
                    stop = min(len(dest), base + len(view) - h)
                    if h + used < base or stop < used:
                        raise ValueError("Missing forward fragment history.")
                    dest[used:stop] = view[h + used - base:h + stop - base]
                    if stop == len(dest):
                        del self.pending[h]
                    else:
                        self.pending[h] = stop
                for t in new_ends:
                    self.poll()
                    if t in self.tails:
                        continue
                    left = max(0, t - e)
                    if left < base or t > base + len(view):
                        raise ValueError("Missing backward fragment history.")
                    self._reserve(t - left, t, "tail")
                    self.tails[t] = bytes(view[left - base:t - base])
        finally:
            self.collect_ns += perf_counter_ns() - begin

    def release_head(self, h):
        self.pending.pop(h, None)
        self.reserved -= len(self.heads.pop(h, b""))

    def clear(self):
        self.heads.clear()
        self.tails.clear()
        self.pending.clear()
        self.reserved = 0

    def record(self):
        return dict(enabled=True, options=asdict(self.options), peak_cache_bytes=self.peak,
                    pair_count=self.pairs, continuous_checks=self.contiguous,
                    trial_count=self.trials, png_checks=self.contiguous + self.trials,
                    accepted=self.accepted, interrupted=self.interrupted,
                    rejected_by_stage=dict(self.rejected))

    def _joins(self, h):
        for t in sorted(self.tails):
            self.poll()
            if self.pairs >= self.options.max_pairs:
                raise SearchLimit("Head/tail pair limit", h, t=t)
            self.pairs += 1
            for x, y in boundaries(h, t, self.size, self.options, self.limits.length):
                self.poll()
                if self.trials >= self.options.max_trials:
                    raise SearchLimit("PNG join trial limit", h, t=t, x=x, y=y)
                data = bytes(self.heads[h][:x-h]) + self.tails[t][-(t-y):]
                yield t, x, y, data

    def continuous_result(self, row, result):
        self.contiguous += 1
        row.update(contiguous_check=result, trials=[], trial_count=0,
                   accepted_trial=None, first_valid_stop=False, fragment_status="Pending")
        if result["length"] is not None:
            row["fragment_status"] = "Contiguous"
            self.release_head(row["start"])
        elif row["start"] % self.options.block:
            row["fragment_status"] = "Unaligned header"

    def search(self, row, progress):
        """Try all valid joins for one head, stopping at its first exact PNG."""
        h = row["start"]
        if self.pending:
            raise ValueError("Incomplete fragment windows.")
        if not self.tails:
            row["fragment_status"] = "No intact IEND"
            return None
        combinations = self._joins(h)
        row["fragment_status"] = "Searching"
        try:
            while True:
                begin = perf_counter_ns()
                try:
                    item = next(combinations, None)
                finally:
                    self.join_ns += perf_counter_ns() - begin
                if item is None:
                    row["fragment_status"] = "Exhausted" if row["trials"] else "No eligible boundaries"
                    return None
                t, x, y, data = item
                ranges = [[h, x], [y, t]]
                self.trials += 1
                row["trial_count"] += 1
                trial = dict(trial=row["trial_count"], h=h, t=t, x=x, y=y,
                             source_ranges=ranges, length=len(data))
                row["trials"].append(trial)
                begin = perf_counter_ns()
                try:
                    trial.update(check_join(data, ranges, self.limits, self.poll))
                except ReadCancelled:
                    trial.update(status="Cancelled", stage="Join validation",
                                 reason="Interrupted before validation completed.")
                    self.interrupted += 1
                    raise
                finally:
                    self.validate_ns += perf_counter_ns() - begin
                progress(self.trials)
                if trial["status"] != "Structure checked":
                    self.rejected[trial["stage"]] += 1
                    continue
                self.accepted += 1
                row.update(status="Reassembled", stage="PNG join", reason=None, error_offset=None,
                           end=t, length=len(data), consumed=len(data), source_ranges=ranges,
                           fragment_status="Accepted", accepted_trial=trial["trial"],
                           first_valid_stop=True, ambiguity=WARNING, details=trial["details"])
                return data
        except SearchLimit:
            row["fragment_status"] = "Incomplete"
            raise
        except ReadCancelled:
            row["fragment_status"] = "Cancelled"
            raise
        finally:
            combinations.close()
            self.release_head(h)
