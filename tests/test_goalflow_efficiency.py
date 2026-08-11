#!/usr/bin/env python3
"""Focused offline tests for the GoalFlow structural-efficiency gate."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import goalflow_efficiency as efficiency  # noqa: E402


CASES_PATH = ROOT / "tests" / "fixtures" / "efficiency" / "cases.json"
BASELINE_PATH = ROOT / "benchmarks" / "baseline-handoff.json"
RUNNER_PATH = ROOT / "benchmarks" / "run_goalflow_benchmark.py"


class GoalFlowEfficiencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases = efficiency.read_json(CASES_PATH)
        self.baseline = efficiency.read_json(BASELINE_PATH)

    def test_case_floor_is_coverage_driven(self) -> None:
        efficiency.validate_cases(self.cases)
        self.assertEqual(11, len(self.cases["cases"]))
        counts = {
            tier: sum(case["tier"] == tier for case in self.cases["cases"])
            for tier in efficiency.TIERS
        }
        self.assertEqual({"simple": 4, "complex": 4, "deep": 3}, counts)
        observed = {behavior for case in self.cases["cases"] for behavior in case["behaviors"]}
        self.assertEqual(efficiency.REQUIRED_BEHAVIORS, observed)
        self.assertEqual(
            {"EFF-08-L", "EFF-08-M", "EFF-08-H"},
            {case["id"] for case in self.cases["cases"] if case["id"].startswith("EFF-08-")},
        )

    def test_each_case_has_exact_bounded_inputs_and_complete_contract(self) -> None:
        efficiency.validate_cases(self.cases)
        for case in self.cases["cases"]:
            self.assertTrue(case["inputs"], case["id"])
            self.assertTrue(case["failure_signals"], case["id"])
            self.assertTrue(case["expected_assertions"], case["id"])
            self.assertEqual("offline_deterministic", case["validation"]["method"])
            self.assertEqual(set(efficiency.METRIC_NAMES), set(case["before_metrics"]))
            self.assertTrue(all(value["provenance"] == "unavailable" for value in case["before_metrics"].values()))
            self.assertEqual("declared", case["expected_route"]["provenance"])

    def test_all_cases_pass_structural_gate(self) -> None:
        result = efficiency.run_benchmark(self.cases, self.baseline)
        self.assertEqual("pass", result["status"])
        self.assertEqual(11, result["summary"]["passed"])
        self.assertEqual(0, result["summary"]["failed"])
        for row in result["rows"]:
            self.assertEqual("pass", row["status"], row)
            self.assertEqual([], row["failures"])
            self.assertEqual("independent", row["validation_strength"]["value"])

    def test_structural_digest_excludes_local_elapsed_measurement(self) -> None:
        first = efficiency.run_benchmark(self.cases, self.baseline)
        second = efficiency.run_benchmark(self.cases, self.baseline)
        self.assertEqual(first["structural_digest"], second["structural_digest"])
        for row in first["rows"]:
            self.assertEqual("measured", row["candidate"]["elapsed_ns"]["provenance"])
            self.assertGreaterEqual(row["candidate"]["elapsed_ns"]["value"], 0)

    def test_budget_overrun_fails_closed(self) -> None:
        changed = copy.deepcopy(self.cases)
        changed["cases"][0]["budgets"]["semantic_total_bytes_max"] = 0
        result = efficiency.run_benchmark(changed, self.baseline)
        row = next(item for item in result["rows"] if item["case_id"] == "EFF-01")
        self.assertEqual("fail", result["status"])
        self.assertIn("budget:semantic_total_bytes", row["failures"])

    def test_route_mismatch_fails_closed(self) -> None:
        changed = copy.deepcopy(self.cases)
        changed["cases"][7]["expected_route"]["effort"] = "high"
        result = efficiency.run_benchmark(changed, self.baseline)
        row = next(item for item in result["rows"] if item["case_id"] == "EFF-08-L")
        self.assertIn("route:mismatch", row["failures"])

    def test_missing_required_behavior_is_rejected(self) -> None:
        changed = copy.deepcopy(self.cases)
        changed["coverage_requirements"]["behaviors"].remove("dual_control_fail_closed")
        with self.assertRaisesRegex(efficiency.EfficiencyError, "accepted scope"):
            efficiency.validate_cases(changed)

    def test_fixture_hash_or_bytes_drift_is_rejected(self) -> None:
        changed = copy.deepcopy(self.cases)
        changed["cases"][0]["inputs"][0]["bytes"] += 1
        with self.assertRaisesRegex(efficiency.EfficiencyError, "bytes/hash mismatch"):
            efficiency.validate_cases(changed)

    def test_handoff_baseline_preserves_provenance_and_non_claims(self) -> None:
        efficiency.validate_baseline(self.baseline)
        metrics = self.baseline["metrics"]
        self.assertEqual({"value": 895396, "provenance": "measured"}, metrics["semantic_total_bytes"])
        self.assertEqual({"value": 666552, "provenance": "derived"}, metrics["semantic_repeated_bytes"])
        self.assertEqual({"value": None, "provenance": "unavailable"}, metrics["elapsed_ns"])
        self.assertTrue(all(value == {"value": None, "provenance": "unavailable"} for value in self.baseline["non_claims"].values()))

    def test_fabricated_live_claim_is_rejected(self) -> None:
        changed = copy.deepcopy(self.baseline)
        changed["non_claims"]["live_model_quality"] = {"value": "better", "provenance": "declared"}
        with self.assertRaisesRegex(efficiency.EfficiencyError, "must remain unavailable"):
            efficiency.validate_baseline(changed)

    def test_runner_writes_machine_readable_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "candidate.json"
            completed = subprocess.run(
                [sys.executable, str(RUNNER_PATH), "--cases", str(CASES_PATH), "--baseline", str(BASELINE_PATH), "--output", str(output)],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual("goalflow_efficiency_benchmark", result["record_type"])
            self.assertEqual("pass", result["status"])
            self.assertEqual(11, len(result["rows"]))
            self.assertRegex(result["structural_digest"], r"^[0-9a-f]{64}$")

    def test_result_rows_keep_live_metrics_unavailable(self) -> None:
        result = efficiency.run_benchmark(self.cases, self.baseline)
        for row in result["rows"]:
            self.assertEqual(efficiency.UNAVAILABLE_CLAIMS, set(row["non_claims"]))
            for value in row["non_claims"].values():
                self.assertEqual({"value": None, "provenance": "unavailable"}, value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
