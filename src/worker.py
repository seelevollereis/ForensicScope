"""Cancellable image reads. Integrity and structural analysis have separate results."""

from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
import platform
import zlib
from pathlib import Path
from threading import Event
from time import perf_counter_ns
from uuid import uuid4

import PySide6
from PySide6.QtCore import QThread, Signal, qVersion

if __package__:
    from .carving import CarvingScan
    from .carving_output import CarvingOutput
    from .directory import (MAX_DIRECTORY_BYTES, DirectoryResult, RootChain,
                            parse_root_directory, plan_root_chain)
    from .evidence import (EvidenceError, ImageDigest, RangeCollector, ReadCancelled,
                           hash_image, hash_stream, stable_image)
    from .mbr import MbrResult, parse_mbr
    from .recovery import RecoveryScan, plan_recovery
    from .recovery_output import RunOutput
else:
    from carving import CarvingScan
    from carving_output import CarvingOutput
    from directory import (MAX_DIRECTORY_BYTES, DirectoryResult, RootChain,
                           parse_root_directory, plan_root_chain)
    from evidence import (EvidenceError, ImageDigest, RangeCollector, ReadCancelled,
                          hash_image, hash_stream, stable_image)
    from mbr import MbrResult, parse_mbr
    from recovery import RecoveryScan, plan_recovery
    from recovery_output import RunOutput


class _ImageWorker(QThread):
    opened = Signal(object)  # A byte count may exceed Qt's 32-bit int.
    progress = Signal(int)

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = path
        self.cancelled = Event()
        self.result: ImageDigest | None = None
        self.error = ""
        self._percent = 0

    def _advance(self, done: int, total: int) -> None:
        percent = min(100, done * 100 // total)
        if percent > self._percent:
            self._percent = percent
            self.progress.emit(percent)

    def run(self) -> None:
        try:
            self._execute()
        except ReadCancelled:
            self.cancelled.set()
        except EvidenceError as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"


class HashWorker(_ImageWorker):
    def __init__(self, path: Path, parent=None, *, capture_ranges=()):
        super().__init__(path, parent)
        self.capture_ranges = tuple(capture_ranges)
        self.mbr: MbrResult | None = None

    def _execute(self):
        digest = hash_image(
            self.path,
            cancelled=self.cancelled.is_set,
            on_open=self.opened.emit,
            on_progress=self._advance,
            capture_ranges=self.capture_ranges,
        )
        if self.cancelled.is_set():
            return
        # A parser fault must never invalidate a completed, stable hash.
        try:
            analysis = parse_mbr(digest.prefix, digest.size)
        except Exception as exc:
            analysis = MbrResult("Analysis error", diagnostics=(
                f"{type(exc).__name__}: {exc}",
            ))
        if not self.cancelled.is_set():
            self.result = digest
            self.mbr = analysis


class DirectoryWorker(_ImageWorker):
    stage = Signal(str)

    def __init__(self, baseline, layout, task_id, parent=None):
        super().__init__(baseline.path, parent)
        self.baseline = baseline
        self.layout = layout
        self.task_id = task_id
        self.plan: RootChain | None = None
        self.directory: DirectoryResult | None = None

    def _check_cancelled(self):
        if self.cancelled.is_set():
            raise ReadCancelled

    def _scan(self, path, image, size):
        """Only pre-read FAT words. Collect directory bytes from the sequential pass."""
        def read_at(offset, count):
            if not 0 <= offset < offset + count <= size:
                raise EvidenceError("FAT entry exceeds the image.")
            image.seek(offset)
            return image.read(count)

        plan = None
        spans = []
        if size == self.baseline.size:
            self.stage.emit("Checking the root directory chain")
            try:
                plan = plan_root_chain(self.layout, read_at, self.cancelled.is_set)
            except (EvidenceError, OSError, ReadCancelled):
                raise
            except Exception as exc:
                # An analysis fault still permits a separate integrity result.
                self.error = f"{type(exc).__name__}: {exc}"
            if plan is not None:
                spans = [(w.offset, w.offset + 4) for w in plan.entries]
                if not plan.error:
                    spans.extend(plan.ranges)

        self._check_cancelled()
        # At most two FAT words per cluster, minimum cluster size 512 bytes.
        budget = MAX_DIRECTORY_BYTES + (MAX_DIRECTORY_BYTES // 512) * 8
        collector = RangeCollector(spans, size, budget)
        self.stage.emit("Verifying the full image and collecting directory bytes")
        image.seek(0)
        digest = hash_stream(path, image, size, cancelled=self.cancelled.is_set,
                             on_progress=self._advance, on_block=collector.consume)
        captured = collector.finish()
        if plan is not None:
            for word in plan.entries:
                self._check_cancelled()
                # Compare all four bytes of the SAME physical word across reads.
                if captured[word.offset] != word.raw:
                    raise EvidenceError(f"FAT entry changed at byte {word.offset}.")
        return digest, plan, captured

    def _execute(self):
        self._check_cancelled()
        source = self.layout.source
        if (source.sha256, source.image_size) != (self.baseline.sha256, self.baseline.size):
            raise EvidenceError("Volume and baseline do not match.")
        with stable_image(self.path) as (path, image, size):
            self.opened.emit(size)
            digest, plan, captured = self._scan(path, image, size)

        # Commit the digest only after stability checks and handle closure.
        self._check_cancelled()
        self.result = digest
        if (digest.size, digest.sha256) != (source.image_size, source.sha256):
            return
        self.plan = plan
        if plan is None or plan.error:
            return
        self.stage.emit("Decoding verified directory entries")
        clusters = {c: captured[span[0]] for c, span in zip(plan.numbers, plan.ranges)}
        result = parse_root_directory(self.layout, plan, clusters,
                                      cancelled=self.cancelled.is_set, task_id=self.task_id)
        self._check_cancelled()
        self.directory = result


class RecoveryWorker(_ImageWorker):
    """Prepare a verified candidate. Only the owning session may commit it."""

    stage = Signal(str)

    def __init__(self, baseline, directory, entry, root, parent=None):
        super().__init__(baseline.path, parent)
        self.baseline = baseline
        self.directory = directory
        self.entry = entry
        self.root = root
        self.run_id = uuid4().hex
        self.started = datetime.now(UTC).isoformat()
        self.output = None
        self.plan = self.scan = None
        self.phase = "Output setup"
        self.scanning = False
        self.read_bytes = 0
        self.output_error = ""
        self.rejection = ""
        self.ready = False
        self.report = None
        self.warning = ""

    @property
    def verification(self):
        if self.result is None:
            return "Not verified" if self.scanning else "Not started"
        if (self.result.size, self.result.sha256) != (self.baseline.size, self.baseline.sha256):
            return "Mismatch"
        return "Match"

    def _consume(self, offset, block):
        self.read_bytes = offset + len(block)
        if self.scan is None:
            return  # Length already differs. Finish the independent integrity check.
        part = self.scan.consume(offset, block)
        if part is not None and not self.output_error:
            try:
                self.output.write(part)
            except OSError as exc:
                # Avoid converting a destination error into a source EvidenceError.
                self.output_error = f"Candidate write failed: {exc}"

    def _execute(self):
        if self.cancelled.is_set():
            raise ReadCancelled
        self.output = RunOutput(self.root, self.path, self.directory.source.slot, self.entry,
                                run_id=self.run_id)
        self.phase = "Planning"
        try:
            self.plan = plan_recovery(self.directory, self.entry, self.baseline)
        except ValueError as exc:
            self.rejection = str(exc)
            return
        self.phase = "Image read"
        self.stage.emit("Checking allocation and verifying the image")
        self.scanning = True
        try:
            with stable_image(self.path) as (path, image, size):
                self.opened.emit(size)
                if size == self.baseline.size:
                    self.scan = RecoveryScan(self.plan, self.cancelled.is_set)
                digest = hash_stream(path, image, size, cancelled=self.cancelled.is_set,
                                     on_progress=self._advance, on_block=self._consume)
            self.result = digest
        finally:
            try:
                self.output.close()
            except OSError as exc:
                self.output_error = f"Candidate close failed: {exc}"

        if self.verification != "Match":
            return
        self.phase = "Allocation and directory"
        self.rejection = self.scan.finish()
        if self.rejection or self.output_error:
            return
        self.phase = "Output read-back"
        self.stage.emit("Checking candidate length and SHA-256")
        self.output.verify(self.entry.size, self.cancelled.is_set)
        self.ready = True

    def _decision(self, current):
        if self.verification == "Mismatch":
            return "Failed", "Image verification", "Image length or SHA-256 differs from the baseline."
        if not current or self.cancelled.is_set():
            return "Cancelled", self.phase, "Cancelled or superseded before publication."
        if self.error:
            return "Failed", self.phase, self.error
        if self.output_error:
            return "Failed", "Output write", self.output_error
        if self.rejection:
            return "Rejected", self.phase, self.rejection
        if self.ready and self.verification == "Match":
            return "Extracted", None, None
        return "Failed", self.phase, "Recovery did not finish."

    def _record(self, status, phase, reason):
        entry, layout = self.entry, self.directory.chain.layout
        source, out = layout.source, self.output
        plan, scan = self.plan, self.scan
        outputs = []
        if status == "Extracted":
            outputs.append({"name": out.file.name, "source_range": list(plan.content),
                            "size": out.bytes_written, "sha256": out.digest.hexdigest()})
        return {
            "run_id": self.run_id, "directory_task": self.directory.task_id,
            "started_utc": self.started, "ended_utc": datetime.now(UTC).isoformat(),
            "image": {"name": self.path.name, "size": self.baseline.size,
                      "baseline_sha256": self.baseline.sha256,
                      "baseline_utc": self.baseline.timestamp,
                      "verification": self.verification, "bytes_read": self.read_bytes,
                      "size_read": self.result.size if self.result else None,
                      "sha256": self.result.sha256 if self.result else None,
                      "verified_utc": self.result.timestamp if self.result else None},
            "volume": {"slot": source.slot, "partition_range": [source.start, source.end],
                       "data_start": layout.data_start, "cluster_size": layout.cluster_size,
                       "fat_mode": "mirrored" if layout.active_fat is None else "active",
                       "active_index": layout.active_fat},
            "entry": {"index": entry.index, "range": list(entry.byte_range),
                      "raw": entry.raw.hex(" ").upper(), "short_name": entry.name,
                      "first_byte_unknown": entry.first_byte_unknown,
                      "created": entry.created, "accessed": entry.accessed,
                      "modified": entry.modified, "time_zone": "Unknown",
                      "raw_times": {"creation": entry.raw[13:18].hex(),
                                    "access": entry.raw[18:20].hex(),
                                    "write": entry.raw[22:26].hex()},
                      "warnings": list(entry.warnings),
                      "slot_matches": scan.slot_match if scan else None},
            "assumption": "Contiguous allocation", "first_cluster": entry.first_cluster,
            "last_cluster": plan.last if plan else None, "declared_size": entry.size,
            "cluster_range_bytes": list(plan.footprint) if plan else None,
            "planned_range": list(plan.content) if plan else None,
            "fat_checks": [f.record() for f in scan.checks] if scan else None,
            "scan_diagnostic": (scan.rejection or None) if scan else None,
            "output_error": self.output_error or None,
            "status": status, "failure_stage": phase, "reason": reason,
            "original_comparison": "Not performed", "output_count": len(outputs),
            "outputs": outputs,
        }

    def finalize(self, current):
        """Run once after thread exit, including when a queued success was cancelled."""
        if self.report is not None:
            return self.report
        self.report = self._record(*self._decision(current))
        if self.output is None:
            self.warning = "No run record saved."
            return self.report
        try:
            self.output.publish(self.report)
        except (OSError, ValueError, TypeError) as exc:
            earlier = self.report["reason"]
            reason = f"{earlier} · {exc}" if earlier else str(exc)
            self.report = self._record("Failed", "Publication", reason)
            try:
                # A failed candidate commit may still allow a record-only run.
                self.output.publish(self.report)
            except (OSError, ValueError, TypeError) as failure:
                self.warning = f"No run record saved: {failure}"
                try:
                    self.output.abandon()
                except OSError as cleanup:
                    self.warning += f"\nCheck staging folder {self.output.stage}: {cleanup}"
        return self.report


class CarvingWorker(_ImageWorker):
    """One read-only pass. Publication waits for the current window's decision."""

    checking_joins = Signal(int)

    def __init__(self, plan, folder, parent=None):
        super().__init__(plan.baseline.path, parent)
        self.plan, self.root = plan, folder
        self.baseline = plan.baseline
        self.started = datetime.now(UTC).isoformat()
        self.clock = perf_counter_ns()
        self.timing = {"read": 0, "image_hash": 0}
        self.read_bytes = 0
        self.scan = self.output = self.report = None
        self.phase = "Output setup"
        self.warning = self.output_error = ""
        self.ready = False
        self._last_trial = -1
        self.commit_ns = 0

    def _join_progress(self, count):
        self.phase = "Checking PNG joins"
        if count != self._last_trial and (count <= 64 or count % 64 == 0):
            self._last_trial = count
            self.checking_joins.emit(count)

    def run(self):
        super().run()
        if self.scan is not None and self.scan.fragments:
            # A failed read or cancellation can bypass finish(). No evidence
            # windows are needed once the worker returns to the main thread.
            self.scan.release()
            self.scan.rows.sort(key=lambda row: row["start"])
            try:
                self.output.prepare_rows(self.scan.rows)
            except (TypeError, ValueError, MemoryError) as exc:
                self.error = f"Could not prepare PNG attempt records: {exc}"
                self.phase = "Run record"

    @property
    def verification(self):
        if self.result is None:
            return "Not verified"
        if (self.result.size, self.result.sha256) != (self.baseline.size, self.baseline.sha256):
            return "Mismatch"
        return "Match"

    def _poll(self):
        if self.cancelled.is_set():
            raise ReadCancelled

    def _stage_file(self, row, data):
        if not self.output_error:
            try:
                self.output.write(row, data, self._poll)
            except (OSError, ValueError) as exc:
                # stable_image maps unhandled OSError to source failures.
                self.output_error = str(exc) or type(exc).__name__

    def _block(self, offset, block):
        self.read_bytes = offset + len(block)
        if self.scan is not None:
            self.scan.consume(offset, block)

    def _execute(self):
        self._poll()
        self.output = CarvingOutput(self.root, self.plan)
        self.phase = "Image read"
        with stable_image(self.path) as (path, image, size):
            self.opened.emit(size)
            if size == self.baseline.size:
                self.scan = CarvingScan(self.plan, self._stage_file, self._poll, self._join_progress)
            digest = hash_stream(path, image, size, cancelled=self.cancelled.is_set,
                                 on_progress=self._advance, on_block=self._block, timing=self.timing)
        self.result = digest
        self._poll()
        if self.verification != "Match":
            return
        self.phase = "Candidate validation"
        self.scan.finish()
        if self.scan.stop or self.output_error:
            return
        self.phase = "Output read-back"
        self.output.verify(self._poll)
        self._poll()
        self.ready = True

    def _decision(self, current):
        if self.verification == "Mismatch":
            return "Failed", "Image verification", "Image size or SHA-256 differs from the baseline."
        if not current or self.cancelled.is_set():
            return "Cancelled", self.phase, "Cancelled or superseded before publication."
        if self.error:
            return "Failed", self.phase, self.error
        if self.output_error:
            return "Failed", "Output write", self.output_error
        if self.scan and self.scan.stop:
            return "Incomplete", "Global limit", self.scan.stop["reason"]
        if self.ready and self.verification == "Match":
            return "Completed", None, None
        return "Failed", self.phase, "Incomplete read or verification."

    def _record(self, status, phase, reason):
        scan = self.scan
        rows = sorted(scan.rows, key=lambda r: r["start"]) if scan else []
        files = self.output.files if status == "Completed" else []
        timing = dict(self.timing, locate=scan.locate_ns if scan else 0,
                      validate=scan.validate_ns if scan else 0)
        if self.output:
            timing.update(self.output.times)
        timing["to_decision"] = perf_counter_ns() - self.clock
        enabled = self.plan.fragments is not None
        report = {
            "run_id": self.plan.run_id, "method": "F5 contiguous carving",
            "started_utc": self.started, "ended_utc": datetime.now(UTC).isoformat(),
            "software": {"application": "ForensicScope F6", "python": platform.python_version(),
                         "pyside": PySide6.__version__, "qt": qVersion(), "zlib": zlib.ZLIB_RUNTIME_VERSION},
            "image": {"name": self.path.name, "size": self.baseline.size,
                      "baseline_sha256": self.baseline.sha256, "baseline_utc": self.baseline.timestamp,
                      "verification": self.verification, "bytes_read": self.read_bytes,
                      "size_read": self.result.size if self.result else None,
                      "sha256": self.result.sha256 if self.result else None,
                      "verified_utc": self.result.timestamp if self.result else None},
            "scan_range": [0, self.baseline.size], "bytes_searched": scan.searched if scan else 0,
            "formats": list(self.plan.formats), "limits": asdict(self.plan.limits),
            "peak_window_bytes": scan.peak_window if scan else 0,
            "global_stop": scan.stop if scan else None, "timings_ns": timing,
            "png_hints": scan.hints if scan and "PNG" in self.plan.formats else None,
            "scope": "Contiguous bytes only. PDF updates outside the inspected window cannot be excluded.",
            "status": status, "failure_stage": phase, "reason": reason,
            "original_comparison": "Not performed", "hit_count": len(rows),
            "passed_count": scan.passed if scan else 0, "output_count": len(files),
            "by_status": dict(Counter(r["status"] for r in rows)), "candidates": rows, "outputs": files,
        }
        if enabled:
            report["method"] = "F5 contiguous carving with F6 PNG reconstruction"
            report["scope"] = ("Contiguous checks first. At most two aligned PNG fragments. "
                               "First valid join per header, uniqueness not established. "
                               "PDF updates outside the inspected window cannot be excluded.")
            search = scan.fragments if scan else None
            report["fragments"] = (search.record() if search else
                                   {"enabled": True, "options": asdict(self.plan.fragments),
                                    "pair_count": 0, "continuous_checks": 0, "trial_count": 0,
                                    "png_checks": 0, "accepted": 0, "interrupted": 0,
                                    "peak_cache_bytes": 0, "rejected_by_stage": {}})
            timing.update(collect=search.collect_ns if search else 0,
                          join=search.join_ns if search else 0,
                          join_validate=search.validate_ns if search else 0)
            report["fragments"]["unchecked_heads"] = [
                row["id"] for row in rows if row["format"] == "PNG" and
                row.get("fragment_status") in (None, "Pending", "Searching", "Incomplete", "Cancelled")]
        return report

    def finalize(self, current):
        if self.report is not None:
            return self.report
        start = perf_counter_ns()
        self.report = self._record(*self._decision(current))
        if not self.output:
            self.warning = "No run record saved."
            return self.report
        try:
            self.output.publish(self.report)
        except (OSError, ValueError, TypeError) as exc:
            self.report = self._record("Failed", "Publication", str(exc))
            try:
                self.output.publish(self.report)
            except (OSError, ValueError, TypeError) as failure:
                self.warning = f"No run record saved: {failure}"
                try:
                    self.output.abandon()
                except OSError as cleanup:
                    self.warning += f"\nCheck staging folder {self.output.stage}: {cleanup}"
        self.commit_ns = perf_counter_ns() - start
        return self.report
