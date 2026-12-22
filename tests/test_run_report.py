"""Check the common projection against real worker results and invalid records."""

from copy import deepcopy
from dataclasses import replace
import json
from unittest.mock import patch

from src.png_fragments import FragmentOptions
from src.run_report import ReportRequest, build_report, encode_report
from tests.carving_samples import png
from tests.run_report_samples import ReportCase, make_recovery, finish, full_search_image
from tests.test_png_fragments_scan import layout, payload


class ProjectionTests(ReportCase):
    def test_e01_single_range_preserves_raw_entry(self):
        a = finish(make_recovery(self.image, self.dest))
        old = deepcopy(a.record)
        j = build_report(ReportRequest(a))
        c = j["common"]
        self.assertEqual(c["artifacts"][0]["source_ranges"], [[2048, 3073]])
        self.assertIsNone(c["counts"]["hit_count"])
        self.assertEqual(c["parameters"]["entry"]["time_zone"], "Unknown")
        self.assertEqual(old, json.loads(encode_report(j))["record"])
        self.assertEqual(old, a.record)

    def test_e02_plan_does_not_imply_output(self):
        a = finish(make_recovery(self.image, self.dest, True))
        c = build_report(ReportRequest(a))["common"]
        self.assertEqual(c["image"]["verification"], "Not started")
        self.assertEqual(c["run"]["status"], "Rejected")
        self.assertEqual(c["artifacts"], [])
        self.assertIsNone(c["image"]["sha256"])

    def test_e03_id_lookup_does_not_use_position_or_digest(self):
        a = self.carve(png()*2)
        a.record["candidates"].reverse()
        a.record["outputs"][0]["candidate_id"] = a.record["candidates"][1]["id"] = 55
        c = build_report(ReportRequest(a))["common"]
        self.assertEqual([e["candidate_id"] for e in c["artifacts"]], [55, 2])
        self.assertEqual([e["artifact_id"] for e in c["artifacts"]], [1, 2])
        self.assertIsNone(c["counts"]["trial_count"])
        self.assertEqual(c["counts"]["output_bytes"], len(png())*2)

    def test_e04_reverse_success(self):
        a = self.reversed()
        c = build_report(ReportRequest(a, selection=(1, 11)))["common"]
        item, = c["artifacts"]
        self.assertEqual(item["source_ranges"], [[4608, 5632], [2048, 3072]])
        self.assertEqual(item["accepted_trial"], 11)
        self.assertEqual(c["counts"]["png_checks"], 12)
        self.assertEqual(c["findings"]["selected_trial"]["trial"], 11)
        self.assertIsNone(build_report(ReportRequest(a))["common"]["findings"]["selected_trial"])

    def test_e05_wrong_or_missing_selection(self):
        a = self.reversed()
        for sel in [(2, 1), (1, 12), (1, 0), (1, -1)]:
            with self.assertRaisesRegex(ValueError, "selected_trial"):
                build_report(ReportRequest(a, selection=sel))
        b = self.carve(bytes(4096), FragmentOptions())
        self.assertEqual(build_report(ReportRequest(b))["common"]["counts"]["trial_count"], 0)

    def test_e06_reject_inconsistent_record(self):
        a = self.reversed()
        for path, val in [(("output_count",), 2), (("outputs", 0, "sha256"), "x"),
                          (("image", "sha256"), "a"*64), (("image", "verification"), "Mismatch"),
                          (("outputs", 0, "candidate_id"), 88), (("outputs", 0, "size"), 1),
                          (("outputs", 0, "source_ranges"), [[2048, 3072], [4608, 5632]]),
                          (("fragments", "png_checks"), 77), (("status",), "Failed")]:
            b = deepcopy(a)
            part = b.record
            for i in path[:-1]:
                part = part[i]
            part[path[-1]] = val
            with self.subTest(path=path), self.assertRaises(ValueError):
                build_report(ReportRequest(b))

    def test_e07_setup_failure_keeps_f4_id(self):
        job = make_recovery(self.image, self.image.parent)
        a = finish(job)
        self.assertEqual(a.record["status"], "Failed")
        self.assertEqual(a.record["run_id"], job.run_id)
        self.assertIsNone(a.folder)
        self.assertTrue(job.run_id)
        c = build_report(ReportRequest(a))["common"]
        self.assertEqual(c["export"]["record_source"], "Memory only")
        self.assertTrue(c["export"]["warning"])
        self.assertEqual(c["run"]["run_id"], job.run_id)

    def test_e07_partial_results_rolled_back(self):
        a = self.carve(layout(payload()) + png(), FragmentOptions(max_trials=1))
        c = build_report(ReportRequest(a))["common"]
        self.assertEqual(c["run"]["status"], "Incomplete")
        self.assertEqual(c["counts"]["passed_count"], 1)
        self.assertEqual(c["counts"]["output_count"], 0)

    def test_e08_binding_and_attribution(self):
        a = self.carve()
        for ref, prep, expected in [("", "", "Not recorded"), ("", "Ada", "Not recorded"),
                                    ("C-5", "Lin", "Provided at export")]:
            c = build_report(ReportRequest(a, ref, prep))["common"]
            self.assertEqual(c["case"]["source"], expected)
            self.assertIsNone(c["case"]["analyst"])
            self.assertIsNone(c["image"]["image_id"])
        b = replace(a, binding=dict(reference="Bound", case_id="1", image_id="2", analyst="A"))
        c = build_report(ReportRequest(b, "Fake", "B"))["common"]
        self.assertEqual(c["case"]["reference"], "Bound")
        self.assertEqual(c["case"]["analyst"], "A")
        self.assertEqual(c["export"]["prepared_by"], "B")
        self.assertEqual(c["image"]["image_id"], "2")

    def test_e09_cancel_large_history(self):
        a = self.carve(full_search_image(), FragmentOptions())
        self.assertEqual(a.record["fragments"]["trial_count"], 16384)
        self.assertEqual(a.record["status"], "Completed")
        with patch("builtins.open", side_effect=AssertionError):
            n = 0
            def poll():
                nonlocal n
                n += 1
                if n == 12:
                    raise InterruptedError
            with self.assertRaises(InterruptedError):
                build_report(ReportRequest(a), poll)
