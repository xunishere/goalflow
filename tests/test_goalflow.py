from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PLUGIN = Path(__file__).resolve().parents[1]
CLI = PLUGIN / "scripts" / "goalflow.py"
SPEC = importlib.util.spec_from_file_location("goalflow_cli", CLI)
assert SPEC and SPEC.loader
gf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gf)


class GoalFlowContractTests(unittest.TestCase):
    def run_cli(self, root: Path, *args: str, expected: int = 0) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "--project-root", str(root), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        return json.loads(process.stdout) if process.stdout else {"stderr": process.stderr}

    def initialize(self, root: Path) -> None:
        plan = self.run_cli(root, "init", "plan", "--runtime-id", "test-runtime")
        plan_path = root / "init-plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.run_cli(root, "init", "apply", "--plan", str(plan_path), "--confirm-sha", plan["plan_sha256"])
        plan_path.unlink()

    def test_plugin_manifest_and_schemas_are_valid_json(self):
        manifest = json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["name"], "goalflow")
        self.assertNotIn("hooks", manifest)
        self.assertNotIn("mcpServers", manifest)
        self.assertNotIn("apps", manifest)
        schemas = sorted((PLUGIN / "assets" / "schemas").glob("*.schema.json"))
        self.assertEqual(len(schemas), 5)
        for path in schemas:
            payload = json.loads(path.read_text())
            self.assertEqual(payload["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_path_containment_and_secret_refusal(self):
        self.assertEqual(gf.safe_relative("docs/output.md"), "docs/output.md")
        for bad in ("../escape", "/absolute", ".env", "data/tokens/key"):
            with self.subTest(path=bad), self.assertRaises(gf.GoalFlowError):
                gf.safe_relative(bad)

    def test_manifest_bounds_and_order(self):
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest",
            "goal_id": "g", "stage_id": "s", "run_id": "r",
            "project_root_identity": "sha256:" + "0" * 64,
            "artifact_root": ".codex-runtime/artifacts/g/s/r",
            "limits": {"max_files": 1, "max_total_bytes": 4},
            "inputs": [{"path": "in.txt", "sha256": "0" * 64, "bytes": 4, "reason": "test"}],
            "outputs": [{"path": "out.txt", "kind": "project_deliverable"}],
            "forbidden": ["secrets"], "context_exception": None,
        }
        gf.validate_manifest(manifest)
        manifest["inputs"][0]["bytes"] = 5
        with self.assertRaises(gf.GoalFlowError):
            gf.validate_manifest(manifest)

    def test_init_goal_stage_and_revision_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g1", "--objective", "bounded", "--expected-revision", "0")
            failed = self.run_cli(root, "goal", "select", "--goal-id", "g1", "--expected-revision", "0", expected=2)
            self.assertIn("stale revision", failed["stderr"])
            self.run_cli(root, "goal", "select", "--goal-id", "g1", "--expected-revision", "1")
            self.run_cli(root, "stage", "append", "--goal-id", "g1", "--stage-id", "planning-1", "--kind", "planning", "--expected-revision", "2")
            self.run_cli(root, "stage", "activate", "--goal-id", "g1", "--stage-id", "planning-1", "--expected-revision", "3")
            report = self.run_cli(root, "recover", "--goal-id", "g1")
            self.assertEqual(report["current_stage_id"], "planning-1")
            self.assertEqual(report["next_action"], "inspect_active_runs")
            validation = self.run_cli(root, "validate")
            self.assertEqual(validation["goals_validated"], 1)

    def test_writer_lock_exact_targets_and_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input.txt").write_text("input", encoding="utf-8")
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "write", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
            manifest = {
                "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "impl", "run_id": "exec",
                "project_root_identity": gf.project_identity(root), "artifact_root": ".codex-runtime/artifacts/g/impl/exec",
                "limits": {"max_files": 1, "max_total_bytes": 10},
                "inputs": [{"path": "input.txt", "sha256": gf.sha256_file(root / "input.txt"), "bytes": 5, "reason": "fixture"}],
                "outputs": [{"path": "output.txt", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
            }
            manifest_path = root / "manifest.json"; manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--objective", "write output", "--profile", "Executor", "--actor-id", "actor-a", "--manifest", str(manifest_path), "--writer", "--expected-revision", "3")
            mismatch = self.run_cli(root, "lock", "acquire", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--target", "other.txt", "--expected-revision", "4", expected=2)
            self.assertIn("exactly match", mismatch["stderr"])
            self.run_cli(root, "lock", "acquire", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--target", "output.txt", "--expected-revision", "4")
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--expected-revision", "5")
            result = {"schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g", "stage_id": "impl", "run_id": "exec", "status": "needs_review", "summary": ["done"], "findings": [], "artifacts": [], "blockers": [], "checks": [{"id": "unit", "status": "passed", "exit_code": 0, "evidence_ref": "log"}], "next_step": "validate"}
            result_path = root / "result.json"; result_path.write_text(json.dumps(result), encoding="utf-8")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--result", str(result_path), "--expected-revision", "6")
            self.run_cli(root, "lock", "release", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--expected-revision", "7")
            self.assertIsNone(self.run_cli(root, "inspect")["writer_slot"])

    def empty_manifest(self, root: Path, goal_id: str, stage_id: str, run_id: str) -> Path:
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest",
            "goal_id": goal_id, "stage_id": stage_id, "run_id": run_id,
            "project_root_identity": gf.project_identity(root),
            "artifact_root": f".codex-runtime/artifacts/{goal_id}/{stage_id}/{run_id}",
            "limits": {"max_files": 1, "max_total_bytes": 1},
            "inputs": [], "outputs": [], "forbidden": ["secrets"], "context_exception": None,
        }
        path = root / f"{run_id}-manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def write_result(self, root: Path, stage_id: str, run_id: str, status: str, **extra) -> Path:
        result = {
            "schema_version": 1, "record_type": "goalflow_run_result",
            "goal_id": "g", "stage_id": stage_id, "run_id": run_id,
            "status": status, "summary": ["bounded"], "findings": [], "artifacts": [],
            "blockers": [], "checks": [{"id": "contract", "status": "passed", "exit_code": 0, "evidence_ref": "fixture"}],
            "next_step": "continue",
        }
        result.update(extra)
        path = root / f"{run_id}-result.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        return path

    def test_invalid_agent_profile_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "bounded", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "review", "--kind", "review", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "review", "--expected-revision", "2")
            manifest = self.empty_manifest(root, "g", "review", "bad-profile")
            failed = self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "review", "--run-id", "bad-profile", "--objective", "bad", "--profile", "daemon-supervisor", "--actor-id", "actor-a", "--manifest", str(manifest), "--expected-revision", "3", expected=2)
            self.assertIn("invalid choice", failed["stderr"])
            self.assertEqual(self.run_cli(root, "inspect")["revision"], 3)

    def test_validation_completion_without_acceptance_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "bounded", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "validation", "--kind", "validation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "validation", "--expected-revision", "2")
            failed = self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--status", "succeeded", "--expected-revision", "3", expected=2)
            self.assertIn("distinct accepted Validator", failed["stderr"])
            recovery = self.run_cli(root, "recover", "--goal-id", "g")
            self.assertEqual(recovery["goal_status"], "active")

    def test_distinct_accepted_validator_allows_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "bounded", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "validation", "--kind", "validation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "validation", "--expected-revision", "2")
            subject_manifest = self.empty_manifest(root, "g", "validation", "subject")
            validator_manifest = self.empty_manifest(root, "g", "validation", "validator")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "validation", "--run-id", "subject", "--objective", "subject work", "--profile", "Executor", "--actor-id", "actor-a", "--manifest", str(subject_manifest), "--expected-revision", "3")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--objective", "validate subject", "--profile", "Validator", "--actor-id", "actor-b", "--manifest", str(validator_manifest), "--verifies-run-id", "subject", "--expected-revision", "4")
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "validation", "--run-id", "subject", "--expected-revision", "5")
            subject_result = self.write_result(root, "validation", "subject", "needs_review")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--run-id", "subject", "--result", str(subject_result), "--expected-revision", "6")
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--expected-revision", "7")
            validator_result = self.write_result(root, "validation", "validator", "succeeded", verifies_run_id="subject", verdict="accept")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--result", str(validator_result), "--expected-revision", "8")
            self.run_cli(root, "accept", "record", "--goal-id", "g", "--validator-run-id", "validator", "--subject-run-id", "subject", "--verdict", "accept", "--expected-revision", "9")
            self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--status", "succeeded", "--expected-revision", "10")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "completed", "--kind", "completed", "--expected-revision", "11")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "completed", "--expected-revision", "12")
            self.assertEqual(self.run_cli(root, "recover", "--goal-id", "g")["goal_status"], "completed")


class LegacyEligibilityTests(unittest.TestCase):
    def base(self) -> dict:
        return {"inventory_complete": True, "read_uncertain": False, "drift": False, "control_lock": "absent", "repository_writer_lock": "absent", "referenced_runs": [], "pending_acceptance": False}

    def case(self, **updates) -> dict:
        value = self.base()
        value.update(updates)
        return value

    def test_completed_and_quiesced(self):
        completed = self.case(task_status="completed", active_stage=None)
        self.assertEqual(gf.classify_legacy_snapshot(completed), "completed")
        quiesced = self.case(task_status="active", active_stage="review", all_known_mutators_stopped=True, mutator_inventory=["session-a"])
        self.assertEqual(gf.classify_legacy_snapshot(quiesced), "quiescence_required")

    def test_refuses_active_uncertain_locked_unknown_and_incomplete(self):
        cases = [
            self.case(task_status="active", referenced_runs=[{"status": "running", "actor_state": "active"}]),
            self.case(task_status="active", read_uncertain=True),
            self.case(task_status="active", repository_writer_lock="held"),
            self.case(task_status="active", referenced_runs=[{"status": "prepared", "actor_state": "unknown"}]),
            self.case(task_status="active", inventory_complete=False),
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(gf.classify_legacy_snapshot(case), "refuse")

    def test_attestation_invalidates_on_bound_change(self):
        plan = {"migration_id": "m1", "project_root_identity": "sha256:" + "1" * 64, "legacy_snapshot_sha256": "2" * 64}
        snapshot = self.case(task_status="completed", active_stage=None)
        inventory = {"mutators": ["session-a"]}
        attestation = gf.build_quiescence_attestation(plan, snapshot, inventory, ["session-a"])
        original = gf.sha256_bytes(gf.canonical_bytes(attestation))
        attestation["stopped_session_ids_or_user_labels"].append("session-b")
        self.assertNotEqual(gf.sha256_bytes(gf.canonical_bytes(attestation)), original)


class MandatoryMigrationRaceTests(unittest.TestCase):
    """All matrix cells execute; this class intentionally contains no skip decorators."""

    def test_h1_h2_races_for_every_write_class_and_barrier(self):
        executions = 0
        for write_class in gf.MIGRATION_WRITE_CLASSES:
            for barrier in gf.MIGRATION_BARRIERS:
                with self.subTest(write_class=write_class, barrier=barrier):
                    outcome = gf.race_outcome("cutover", barrier)
                    self.assertIn(outcome["authority"], {"legacy", "none", "goalflow"})
                    if barrier in {"after_h1_before_h2", "during_h2"}:
                        self.assertEqual(outcome["publication"], "drift_before_commit")
                    if barrier == "after_h2_before_tombstone":
                        self.assertEqual(outcome["publication"], "quiescence_violation_after_H2")
                    executions += 1
        self.assertEqual(executions, len(gf.MIGRATION_WRITE_CLASSES) * len(gf.MIGRATION_BARRIERS))

    def test_goalflow_transaction_races_preserve_committed_writer(self):
        executions = 0
        for barrier in gf.TRANSACTION_BARRIERS:
            with self.subTest(barrier=barrier):
                outcome = gf.race_outcome("transaction", barrier, writer_slot=True)
                self.assertTrue(outcome["writer_slot_preserved"])
                self.assertIn(outcome["publication"], {"unchanged_blocked", "commit_then_incident"})
                executions += 1
        self.assertEqual(executions, len(gf.TRANSACTION_BARRIERS))

    def test_executor_lifetime_races_detect_but_do_not_claim_fencing(self):
        executions = 0
        for barrier in gf.EXECUTOR_BARRIERS:
            with self.subTest(barrier=barrier):
                outcome = gf.race_outcome("executor", barrier)
                self.assertEqual(outcome["publication"], "reject_success")
                self.assertTrue(outcome["writer_slot_preserved"])
                self.assertFalse(outcome["physical_write_prevented"])
                executions += 1
        self.assertEqual(executions, len(gf.EXECUTOR_BARRIERS))

    def test_post_cutover_history_isolation_contract(self):
        source = (PLUGIN / "scripts" / "goalflow.py").read_text()
        recovery = source[source.index("def command_read"):source.index("def command_goal")]
        self.assertIn("runtime.load()", recovery)
        self.assertNotIn("legacy", recovery.lower())
        self.assertNotIn("rglob", recovery)

    def test_rollback_fails_closed_without_exact_restore_authority(self):
        source = (PLUGIN / "scripts" / "goalflow.py").read_text()
        self.assertIn("rollback requires an exact separately authorized restore plan", source)


if __name__ == "__main__":
    unittest.main()
