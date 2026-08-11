from __future__ import annotations

import copy
import errno
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


PLUGIN = Path(__file__).resolve().parents[1]
CLI = PLUGIN / "scripts" / "goalflow.py"
SPEC = importlib.util.spec_from_file_location("goalflow_cli", CLI)
assert SPEC and SPEC.loader
gf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gf)


def schema_accepts(schema: dict, instance: object) -> bool:
    """Small standard-library Draft 2020-12 evaluator for the parity fixture keywords used here."""
    root = schema

    def resolve(reference: str) -> dict:
        if not reference.startswith("#/"):
            raise AssertionError(f"fixture evaluator only supports local refs: {reference}")
        node = root
        for part in reference[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def valid(node: dict, value: object) -> bool:
        if "$ref" in node and not valid(resolve(node["$ref"]), value):
            return False
        if "const" in node and value != node["const"]:
            return False
        if "enum" in node and value not in node["enum"]:
            return False
        expected_type = node.get("type")
        if expected_type is not None:
            names = expected_type if isinstance(expected_type, list) else [expected_type]
            matches = {
                "object": lambda: isinstance(value, dict),
                "array": lambda: isinstance(value, list),
                "string": lambda: isinstance(value, str),
                "integer": lambda: isinstance(value, int) and not isinstance(value, bool),
                "boolean": lambda: isinstance(value, bool),
                "null": lambda: value is None,
            }
            if not any(matches[name]() for name in names):
                return False
        if "allOf" in node and not all(valid(item, value) for item in node["allOf"]):
            return False
        if "anyOf" in node and not any(valid(item, value) for item in node["anyOf"]):
            return False
        if "oneOf" in node and sum(valid(item, value) for item in node["oneOf"]) != 1:
            return False
        if "not" in node and valid(node["not"], value):
            return False
        if isinstance(value, dict):
            required = node.get("required", [])
            if any(key not in value for key in required):
                return False
            for trigger, dependencies in node.get("dependentRequired", {}).items():
                if trigger in value and any(key not in value for key in dependencies):
                    return False
            properties = node.get("properties", {})
            if node.get("additionalProperties") is False and any(key not in properties for key in value):
                return False
            if any(key in value and not valid(child, value[key]) for key, child in properties.items()):
                return False
            if "propertyNames" in node and any(not valid(node["propertyNames"], key) for key in value):
                return False
        if isinstance(value, list):
            if len(value) < node.get("minItems", 0) or len(value) > node.get("maxItems", len(value)):
                return False
            if node.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
                return False
            if "items" in node and any(not valid(node["items"], item) for item in value):
                return False
        if isinstance(value, str):
            if len(value) < node.get("minLength", 0) or len(value) > node.get("maxLength", len(value)):
                return False
            if "pattern" in node and re.search(node["pattern"], value) is None:
                return False
        if isinstance(value, int) and not isinstance(value, bool):
            if value < node.get("minimum", value) or value > node.get("maximum", value):
                return False
        return True

    return valid(schema, instance)


class GoalFlowContractTests(unittest.TestCase):
    def run_cli(self, root: Path, *args: str, expected: int = 0) -> dict:
        legacy_roots = getattr(self, "_legacy_roots", set())
        compatibility = ["--compatibility-mode", "legacy-v1"] if str(root.resolve()) in legacy_roots else []
        process = subprocess.run(
            [sys.executable, str(CLI), "--project-root", str(root), *compatibility, *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        if process.returncode == 0 and len(args) >= 2 and args[:2] == ("goal", "create-legacy"):
            legacy_roots.add(str(root.resolve()))
            self._legacy_roots = legacy_roots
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
        self.assertEqual(len(schemas), 11)
        for path in schemas:
            payload = json.loads(path.read_text())
            self.assertEqual(payload["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_path_structure_and_scoped_security_policy_are_separate(self):
        self.assertEqual(gf.safe_relative("docs/output.md"), "docs/output.md")
        self.assertEqual(gf.safe_relative("secret/x"), "secret/x")
        for bad in ("../escape", "/absolute", "a\\b", "CON.txt", "file:stream", "tail. "):
            with self.subTest(layer="structure", path=bad), self.assertRaises(gf.GoalFlowError):
                gf.safe_relative(bad)
        for bad in (".env", "secret/x", "data/tokens/key", "credentials.json", "keys/private_key.pem", "id_rsa"):
            with self.subTest(layer="policy", path=bad), self.assertRaises(gf.GoalFlowError):
                gf.enforce_scoped_path_policy(bad)
        self.assertEqual(gf.normalize_cli_relative("a\\b"), "a/b")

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

    def test_manifest_rejects_caller_context_payload(self):
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest",
            "goal_id": "g", "stage_id": "s", "run_id": "r",
            "project_root_identity": "sha256:" + "0" * 64,
            "artifact_root": ".codex-runtime/artifacts/g/s/r",
            "limits": {"max_files": 1, "max_total_bytes": 1},
            "inputs": [], "outputs": [], "forbidden": ["secrets"],
            "context_exception": {"prior_summary": "copied parent transcript"},
        }
        with self.assertRaisesRegex(gf.GoalFlowError, "canonical telemetry envelope"):
            gf.validate_manifest(manifest)
        schema = json.loads((PLUGIN / "assets/schemas/run-manifest.schema.json").read_text())
        self.assertFalse(schema_accepts(schema, manifest))

    def test_run_telemetry_is_bounded_provenance_tagged_and_reports_input_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.txt"
            source.write_text("payload", encoding="utf-8")
            self.initialize(root)
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "reuse", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")

            def manifest_for(run_id: str, locator: dict | None = None) -> dict:
                item = {
                    "path": "source.txt", "sha256": gf.sha256_file(source),
                    "bytes": source.stat().st_size, "reason": "fixture reason is never telemetry",
                }
                if locator is not None:
                    item["locator"] = copy.deepcopy(locator)
                return {
                    "schema_version": 1, "record_type": "goalflow_run_manifest",
                    "goal_id": "g", "stage_id": "impl", "run_id": run_id,
                    "project_root_identity": gf.project_identity(root),
                    "artifact_root": f".codex-runtime/artifacts/g/impl/{run_id}",
                    "limits": {"max_files": 1, "max_total_bytes": 64},
                    "inputs": [item], "outputs": [], "forbidden": ["secrets"],
                    "context_exception": None,
                }

            first_path = root / "first-manifest.json"
            first_path.write_text(json.dumps(manifest_for("first")), encoding="utf-8")
            first = self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "first", "--objective", "first", "--profile", "Executor", "--actor-id", "actor-a", "--manifest", str(first_path), "--expected-revision", "3")
            self.assertEqual(first["result_profile"], "control")
            telemetry = first["telemetry"]
            gf.validate_run_telemetry(telemetry)
            self.assertLessEqual(len(gf.canonical_bytes(telemetry)), gf.MAX_RUN_TELEMETRY_BYTES)
            serialized = json.dumps(telemetry, sort_keys=True)
            for forbidden in gf.TELEMETRY_FORBIDDEN_KEYS:
                self.assertNotIn(f'"{forbidden}"', serialized)
            self.assertEqual(telemetry["metrics"]["semantic_reused_bytes"], {"value": 0, "provenance": "measured"})
            self.assertEqual(telemetry["metrics"]["model_assignment"], {"value": "Executor", "provenance": "declared"})
            for unavailable in ("model_quality", "quota", "cost", "service_latency"):
                self.assertEqual(telemetry["metrics"][unavailable], {"value": None, "provenance": "unavailable"})

            runtime = gf.Runtime(root, allow_legacy_v1=True)
            goal = runtime.goal(runtime.load(), "g")
            first_manifest = gf.run_manifest(goal["runs"]["first"], runtime)
            self.assertIsNone(first_manifest["context_exception"]["declared_context_exception"])
            locator = first_manifest["inputs"][0]["locator"]
            self.assertEqual(locator["reuse"], "created")

            second_path = root / "second-manifest.json"
            second_path.write_text(json.dumps(manifest_for("second", locator)), encoding="utf-8")
            second = self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "second", "--objective", "second", "--profile", "Reviewer", "--actor-id", "actor-b", "--manifest", str(second_path), "--result-profile", "decision", "--expected-revision", "4")
            self.assertEqual(second["result_profile"], "decision")
            self.assertEqual(second["telemetry"]["metrics"]["semantic_reused_bytes"], {"value": 7, "provenance": "measured"})
            goal = runtime.goal(runtime.load(), "g")
            second_manifest = gf.run_manifest(goal["runs"]["second"], runtime)
            self.assertEqual(goal["runs"]["first"]["result_profile"], "control")
            self.assertEqual(goal["runs"]["second"]["result_profile"], "decision")
            self.assertEqual(second_manifest["inputs"][0]["locator"]["reuse"], "reused")
            self.assertEqual(second_manifest["inputs"][0]["locator"]["sha256"], locator["sha256"])

            result = {
                "schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g",
                "stage_id": "impl", "run_id": "first", "status": "needs_review",
                "summary": ["bounded"], "findings": [], "artifacts": [], "blockers": [],
                "checks": [], "next_step": "validate",
            }
            gf.validate_result(result)
            self.assertLessEqual(len(gf.canonical_bytes(result)), gf.MAX_RESULT_BYTES)

    def test_content_addressed_input_reuse_fails_closed_for_unsafe_references(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Input.txt"
            source.write_text("stable", encoding="utf-8")
            self.initialize(root)
            runtime = gf.Runtime(root)

            def manifest(path: str = "Input.txt") -> dict:
                return {
                    "schema_version": 1, "record_type": "goalflow_run_manifest",
                    "goal_id": "g", "stage_id": "s", "run_id": "r",
                    "project_root_identity": gf.project_identity(root),
                    "artifact_root": ".codex-runtime/artifacts/g/s/r",
                    "limits": {"max_files": 2, "max_total_bytes": 64},
                    "inputs": [{"path": path, "sha256": gf.sha256_file(source), "bytes": 6, "reason": "fixture"}],
                    "outputs": [], "forbidden": ["secrets"], "context_exception": None,
                }

            prepared = manifest()
            gf.prepare_manifest_input_bindings(runtime, prepared, "Executor")
            locator = copy.deepcopy(prepared["inputs"][0]["locator"])

            missing = manifest(); missing_digest = "e" * 64
            missing["inputs"][0]["locator"] = {**locator, "ref": f"objects/sha256/{missing_digest}.json", "sha256": missing_digest}
            with self.assertRaisesRegex(gf.GoalFlowError, "missing|unreadable"):
                gf.prepare_manifest_input_bindings(runtime, missing, "Executor")

            malformed_ref, malformed_digest = runtime.object_write({})
            malformed = manifest()
            malformed["inputs"][0]["locator"] = {**locator, "ref": malformed_ref, "sha256": malformed_digest}
            with self.assertRaisesRegex(gf.GoalFlowError, "malformed"):
                gf.prepare_manifest_input_bindings(runtime, malformed, "Executor")

            drifted = manifest(); drifted["inputs"][0]["locator"] = copy.deepcopy(locator)
            source.write_text("change", encoding="utf-8")
            with self.assertRaisesRegex(gf.GoalFlowError, "drift"):
                gf.prepare_manifest_input_bindings(runtime, drifted, "Executor")
            source.write_text("stable", encoding="utf-8")

            traversal = manifest(); traversal["inputs"][0]["path"] = "../Input.txt"
            with self.assertRaisesRegex(gf.GoalFlowError, "safe normalized"):
                gf.prepare_manifest_input_bindings(runtime, traversal, "Executor")

            symlink = root / "linked.txt"
            try:
                symlink.symlink_to(source.name)
            except OSError:
                pass
            else:
                linked = manifest("linked.txt")
                with self.assertRaisesRegex(gf.GoalFlowError, "symlink|reparse"):
                    gf.prepare_manifest_input_bindings(runtime, linked, "Executor")

            aliased = manifest("input.txt")
            aliased["inputs"][0]["locator"] = copy.deepcopy(locator)
            with self.assertRaisesRegex(gf.GoalFlowError, "alias"):
                gf.load_input_reference(runtime, aliased, aliased["inputs"][0])

    def test_reuse_observation_rejects_ancestor_symlink_before_directory_dereference(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            external = base / "external"
            root.mkdir()
            external.mkdir()
            (external / "input.txt").write_text("outside", encoding="utf-8")
            linked = root / "linked"
            try:
                linked.symlink_to(external, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")

            real_listdir = gf.os.listdir
            path_enumerations = []

            def guarded_listdir(target):
                if not isinstance(target, int):
                    path_enumerations.append(os.fspath(target))
                    if Path(target) == linked:
                        raise AssertionError("symlinked ancestor was dereferenced during alias inspection")
                return real_listdir(target)

            with patch.object(gf.os, "listdir", side_effect=guarded_listdir) as listdir_spy:
                supported = set(gf.os.supports_fd)
                supported.add(listdir_spy)
                with patch.object(gf.os, "supports_fd", supported):
                    with self.assertRaisesRegex(gf.GoalFlowError, "symlink/reparse"):
                        gf.secure_reuse_input_observation(root, "linked/input.txt", max_bytes=64)

            self.assertEqual(path_enumerations, [])
            self.assertEqual(listdir_spy.call_count, 1)

    def test_init_goal_stage_and_revision_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g1", "--objective", "bounded", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            failed = self.run_cli(root, "goal", "select", "--goal-id", "g1", "--expected-revision", "0", expected=2)
            self.assertIn("stale revision", failed["stderr"])
            self.run_cli(root, "goal", "select", "--goal-id", "g1", "--expected-revision", "1")
            self.run_cli(root, "stage", "append", "--goal-id", "g1", "--stage-id", "planning-1", "--kind", "planning", "--expected-revision", "2")
            self.run_cli(root, "stage", "activate", "--goal-id", "g1", "--stage-id", "planning-1", "--expected-revision", "3")
            report = self.run_cli(root, "recover", "--goal-id", "g1")
            self.assertEqual(report["current_stage_id"], "planning-1")
            self.assertEqual(report["next_action"], "prepare_bounded_run")
            self.assertLessEqual(len(gf.canonical_bytes(report)), gf.MAX_RECOVERY_BYTES)
            validation = self.run_cli(root, "validate")
            self.assertEqual(validation["goals_validated"], 1)

    def test_recognized_legacy_authority_requires_exact_migration_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "plan" / "orchestration" / "state.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text('{"legacy":true}\n', encoding="utf-8")
            failed = self.run_cli(root, "init", "plan", "--runtime-id", "test-runtime", expected=2)
            self.assertIn("recognized legacy authority", failed["stderr"])
            self.assertFalse((root / ".codex-runtime").exists())

            legacy.unlink()
            self.initialize(root)
            legacy.write_text('{"legacy":"tombstoned"}\n', encoding="utf-8")
            failed = self.run_cli(root, "inspect", expected=2)
            self.assertIn("dual control planes", failed["stderr"])
            valid, _ = gf.goalflow_tasks.valid_codex_runtime(root)
            self.assertFalse(valid)

            state_path = root / ".codex-runtime" / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["migration"] = {
                "status": "active",
                "authority_binding": {
                    "migration_id": "legacy-cutover",
                    "plan_sha256": "0" * 64,
                    "paths": [{
                        "path": "plan/orchestration/state.json",
                        "sha256": gf.sha256_file(legacy),
                    }],
                },
                "mutation_count_since_cutover": 0,
            }
            state_path.write_bytes(gf.canonical_bytes(state))
            self.assertEqual(self.run_cli(root, "inspect")["runtime_id"], "test-runtime")
            valid, detail = gf.goalflow_tasks.valid_codex_runtime(root)
            self.assertTrue(valid, detail)
            with patch.object(gf.os, "supports_dir_fd", set()):
                with self.assertRaisesRegex(gf.GoalFlowError, "lacks secure dir_fd"):
                    gf.secure_bound_file_digest(root, "plan/orchestration/state.json")
                with self.assertRaisesRegex(gf.goalflow_tasks.GoalFlowTaskError, "lacks secure dir_fd"):
                    gf.goalflow_tasks.secure_regular_file_sha256(root, "plan/orchestration/state.json")

            same_content = root / "same-content-legacy.json"
            same_content.write_bytes(legacy.read_bytes())
            legacy.unlink()
            try:
                legacy.symlink_to(same_content)
            except OSError:
                legacy.write_bytes(same_content.read_bytes())
            else:
                failed = self.run_cli(root, "inspect", expected=2)
                self.assertRegex(failed["stderr"], "symlink|reparse|securely hash")
                valid, _ = gf.goalflow_tasks.valid_codex_runtime(root)
                self.assertFalse(valid)
                legacy.unlink()
                legacy.write_bytes(same_content.read_bytes())

            legacy.write_text('{"legacy":"drifted"}\n', encoding="utf-8")
            failed = self.run_cli(root, "inspect", expected=2)
            self.assertIn("binding drift", failed["stderr"])
            valid, _ = gf.goalflow_tasks.valid_codex_runtime(root)
            self.assertFalse(valid)

    def test_recovery_refuses_to_guess_between_actionable_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "bounded", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
            for offset, run_id in enumerate(("one", "two"), start=3):
                manifest = self.empty_manifest(root, "g", "impl", run_id)
                self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", run_id, "--objective", run_id, "--profile", "Executor", "--actor-id", f"actor-{run_id}", "--manifest", str(manifest), "--expected-revision", str(offset))
            recovery = self.run_cli(root, "recover", "--goal-id", "g", "--compact")
            self.assertEqual(recovery["unfinished_run_ids"], ["one", "two"])
            self.assertIsNone(recovery["current_run"])
            self.assertEqual(recovery["next_action"], "resolve_run_ambiguity")
            self.assertIn("ambiguous_actionable_runs:2", recovery["blockers"])

    def test_bounded_recovery_view_counts_utf8_bytes(self):
        with self.assertRaises(gf.GoalFlowError):
            gf.bounded_view({"value": "界" * 6000}, label="fixture")

    def test_new_result_context_is_single_line_bounded_and_nonrepetitive(self):
        result = {
            "schema_version": 1, "record_type": "goalflow_run_result",
            "goal_id": "g", "stage_id": "s", "run_id": "r", "status": "needs_review",
            "summary": ["one canonical outcome"], "findings": ["F1: scoped issue"],
            "artifacts": ["report.txt"], "blockers": [], "checks": [], "next_step": "validate report.txt",
        }
        gf.validate_result(result)
        gf.validate_new_result_context(result, "control")
        decision = copy.deepcopy(result)
        decision["findings"] = ["d " * 250]
        with self.assertRaisesRegex(gf.GoalFlowError, "entry exceeds"):
            gf.validate_new_result_context(decision, "control")
        gf.validate_new_result_context(decision, "decision")
        evidence = copy.deepcopy(result)
        evidence["findings"] = [f"E{index:02d}: " + ("e" * 180) for index in range(13)]
        with self.assertRaisesRegex(gf.GoalFlowError, "count exceeds"):
            gf.validate_new_result_context(evidence, "decision")
        gf.validate_new_result_context(evidence, "evidence")
        byte_heavy = copy.deepcopy(result)
        byte_heavy["summary"] = ["界" * 600]
        with self.assertRaisesRegex(gf.GoalFlowError, "control projection byte budget"):
            gf.validate_new_result_context(byte_heavy, "control")
        with self.assertRaisesRegex(gf.GoalFlowError, "invalid Run Result projection"):
            gf.validate_new_result_context(result, "unbounded")
        duplicate = copy.deepcopy(result)
        duplicate["next_step"] = "one canonical outcome"
        with self.assertRaisesRegex(gf.GoalFlowError, "repeats parent-facing text"):
            gf.validate_new_result_context(duplicate, "control")
        multiline = copy.deepcopy(result)
        multiline["findings"] = ["line one\nline two"]
        with self.assertRaisesRegex(gf.GoalFlowError, "single-line"):
            gf.validate_new_result_context(multiline, "control")
        raw_field = copy.deepcopy(result); raw_field["transcript"] = "payload"
        with self.assertRaisesRegex(gf.GoalFlowError, "incomplete or unknown"):
            gf.validate_result(raw_field)
        embedded = copy.deepcopy(result); embedded["summary"] = ["data:image/png;base64,AAAA"]
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(embedded, "evidence")
        encoded = copy.deepcopy(result); encoded["findings"] = ["A" * 256]
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(encoded, "evidence")
        encoded_url = copy.deepcopy(result); encoded_url["findings"] = [("A-_" * 86)[:256]]
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(encoded_url, "evidence")
        encoded_url_padded = copy.deepcopy(result); encoded_url_padded["findings"] = [("A-_" * 85)[:254] + "=="]
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(encoded_url_padded, "evidence")
        markup = copy.deepcopy(result); markup["summary"] = ["<picture><source srcset='artifact'>"]
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(markup, "evidence")
        fenced = copy.deepcopy(result); fenced["next_step"] = "~~~payload~~~"
        with self.assertRaisesRegex(gf.GoalFlowError, "embedded payload carrier"):
            gf.validate_new_result_context(fenced, "evidence")
        legacy = copy.deepcopy(result)
        legacy["summary"] = ["l" * 1_200]
        legacy["findings"] = ["legacy\ntext"]
        legacy["checks"] = [
            {"id": f"c{index}", "status": "passed", "exit_code": 0, "evidence_ref": "legacy.log"}
            for index in range(100)
        ]
        gf.validate_result(legacy)
        gf.validate_new_result_context(legacy, None)

    def test_outputs_pages_legal_long_paths_within_byte_budget(self):
        entries = [
            {"goal_id": "g", "path": f"{index:03d}/" + ("😀" * 4092), "sha256": "0" * 64, "bytes": 1}
            for index in range(10)
        ]
        first = gf.paginated_outputs("g", "completed", entries, offset=0, limit=10)
        self.assertTrue(first["has_more"])
        self.assertGreater(first["count"], 0)
        self.assertLess(first["count"], len(entries))
        self.assertLessEqual(len(gf.canonical_bytes(first)), gf.MAX_OUTPUT_PAGE_BYTES)
        with self.assertRaisesRegex(gf.GoalFlowError, "require --view-digest"):
            gf.paginated_outputs("g", "completed", entries, offset=first["next_offset"], limit=10)
        second = gf.paginated_outputs(
            "g", "completed", entries,
            offset=first["next_offset"], limit=10,
            expected_view_digest=first["view_digest"],
        )
        self.assertGreater(second["count"], 0)
        self.assertLessEqual(len(gf.canonical_bytes(second)), gf.MAX_OUTPUT_PAGE_BYTES)
        changed = [*entries]
        changed[-1] = {**changed[-1], "sha256": "1" * 64}
        with self.assertRaisesRegex(gf.GoalFlowError, "view changed"):
            gf.paginated_outputs(
                "g", "completed", changed,
                offset=first["next_offset"], limit=10,
                expected_view_digest=first["view_digest"],
            )

    def test_writer_lock_exact_targets_and_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input.txt").write_text("input", encoding="utf-8")
            self.initialize(root)
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "write", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
            manifest = {
                "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "impl", "run_id": "exec",
                "project_root_identity": gf.project_identity(root), "artifact_root": ".codex-runtime/artifacts/g/impl/exec",
                "limits": {"max_files": 1, "max_total_bytes": 10},
                "inputs": [{"path": "input.txt", "sha256": gf.sha256_file(root / "input.txt"), "bytes": 5, "reason": "fixture"}],
                "outputs": [{"path": "build/output.txt", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
            }
            manifest_path = root / "manifest.json"; manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            prepared = self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--objective", "write output", "--profile", "Executor", "--actor-id", "actor-a", "--manifest", str(manifest_path), "--writer", "--expected-revision", "3")
            self.assertEqual(prepared["result_profile"], "control")
            mismatch = self.run_cli(root, "lock", "acquire", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--target", "other.txt", "--expected-revision", "4", expected=2)
            self.assertIn("exactly match", mismatch["stderr"])
            self.run_cli(root, "lock", "acquire", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--target", "build\\output.txt", "--expected-revision", "4")
            inspection = self.run_cli(root, "inspect")["writer_slot"]
            self.assertEqual(inspection["target_count"], 1)
            self.assertNotIn("targets", inspection)
            compact_recovery = self.run_cli(root, "recover", "--goal-id", "g")
            self.assertEqual(compact_recovery["writer_slot"]["target_count"], 1)
            self.assertEqual(compact_recovery["current_run"]["result_profile"], "control")
            self.assertNotIn("targets", compact_recovery["writer_slot"])
            self.assertEqual(compact_recovery["next_action"], "reconcile_writer")
            compatible_recovery = self.run_cli(root, "recover", "--goal-id", "g", "--legacy-full")
            self.assertEqual(compatible_recovery["writer_slot"]["targets"], ["build/output.txt"])
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--expected-revision", "5")
            result = {"schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g", "stage_id": "impl", "run_id": "exec", "status": "needs_review", "summary": ["done"], "findings": [], "artifacts": [], "blockers": [], "checks": [{"id": "unit", "status": "passed", "exit_code": 0, "evidence_ref": "log"}], "next_step": "validate"}
            result_path = root / "result.json"; result_path.write_text(json.dumps(result), encoding="utf-8")
            checkpointed = self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--result", str(result_path), "--expected-revision", "6")
            self.assertEqual(checkpointed["result_profile"], "control")
            self.assertRegex(checkpointed["result_ref"], r"^objects/sha256/[0-9a-f]{64}\.json$")
            self.assertEqual(checkpointed["result_sha256"], checkpointed["result_ref"].split("/")[-1][:-5])
            self.assertEqual(checkpointed["result_bytes"], len(gf.canonical_bytes(result)))
            self.run_cli(root, "lock", "release", "--goal-id", "g", "--stage-id", "impl", "--run-id", "exec", "--expected-revision", "7")
            self.assertIsNone(self.run_cli(root, "inspect")["writer_slot"])

    def prepare_locked_assured_writer(self, root: Path) -> int:
        self.initialize(root)
        self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "assured writer", "--expected-revision", "0")
        self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
        self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest",
            "goal_id": "g", "stage_id": "impl", "run_id": "writer",
            "project_root_identity": gf.project_identity(root),
            "artifact_root": ".codex-runtime/artifacts/g/impl/writer",
            "limits": {"max_files": 1, "max_total_bytes": 64},
            "inputs": [],
            "outputs": [{"path": "paper.md", "kind": "project_deliverable"}],
            "forbidden": ["secrets"], "context_exception": None,
        }
        manifest_path = root / "writer-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--objective", "write paper", "--profile", "Executor", "--actor-id", "writer-session", "--manifest", str(manifest_path), "--writer", "--expected-revision", "3")
        self.run_cli(root, "lock", "acquire", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--target", "paper.md", "--expected-revision", "4")
        self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--expected-revision", "5")
        (root / "paper.md").write_text("writer output\n", encoding="utf-8")
        result = {
            "schema_version": 1, "record_type": "goalflow_run_result",
            "goal_id": "g", "stage_id": "impl", "run_id": "writer",
            "status": "succeeded", "summary": ["implementation complete"],
            "findings": [], "artifacts": [], "blockers": [], "checks": [],
            "next_step": "validate",
        }
        result_path = root / "writer-result.json"
        result_path.write_text(json.dumps(result), encoding="utf-8")
        self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--result", str(result_path), "--expected-revision", "6")
        return 7

    def test_successful_writer_checkpoint_waits_for_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            revision = self.prepare_locked_assured_writer(root)
            runtime = gf.Runtime(root)
            goal = runtime.goal(runtime.load(), "g")
            self.assertEqual(goal["runs"]["writer"]["status"], "awaiting_validation")
            self.assertEqual(gf.run_result(goal["runs"]["writer"], runtime)["status"], "succeeded")

            self.run_cli(root, "lock", "release", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--expected-revision", str(revision))
            failed = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision + 1), expected=2)
            self.assertIn("latest delivery Run is not succeeded", failed["stderr"])

    def test_release_recovers_historical_succeeded_writer_with_held_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            revision = self.prepare_locked_assured_writer(root)
            runtime = gf.Runtime(root)
            with runtime.mutation("synthesize historical writer checkpoint", revision) as state:
                base_revision = state["revision"]
                goal = runtime.goal(state, "g")
                goal["runs"]["writer"]["status"] = "succeeded"
                runtime.commit_goal(state, goal, base_revision=base_revision)
            revision += 1

            self.run_cli(root, "lock", "release", "--goal-id", "g", "--stage-id", "impl", "--run-id", "writer", "--expected-revision", str(revision))
            self.assertIsNone(self.run_cli(root, "inspect")["writer_slot"])
            failed = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision + 1), expected=2)
            self.assertIn("lack current passing tool validation", failed["stderr"])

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
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "bounded", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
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
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "bounded", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "validation", "--kind", "validation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "validation", "--expected-revision", "2")
            failed = self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--status", "succeeded", "--expected-revision", "3", expected=2)
            self.assertIn("distinct accepted Validator", failed["stderr"])
            recovery = self.run_cli(root, "recover", "--goal-id", "g", "--compact")
            self.assertEqual(recovery["goal_status"], "active")

    def test_distinct_accepted_validator_allows_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "g", "--objective", "bounded", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "implementation", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "implementation", "--expected-revision", "2")
            subject_manifest = self.empty_manifest(root, "g", "implementation", "subject")
            subject_payload = json.loads(subject_manifest.read_text(encoding="utf-8"))
            subject_payload["outputs"] = [{"path": "accepted/report.md", "kind": "project_deliverable"}]
            subject_manifest.write_text(json.dumps(subject_payload), encoding="utf-8")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "implementation", "--run-id", "subject", "--objective", "subject work", "--profile", "Executor", "--actor-id", "actor-a", "--manifest", str(subject_manifest), "--expected-revision", "3")
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "implementation", "--run-id", "subject", "--expected-revision", "4")
            subject_result = self.write_result(root, "implementation", "subject", "needs_review")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "implementation", "--run-id", "subject", "--result", str(subject_result), "--expected-revision", "5")
            self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "implementation", "--status", "succeeded", "--expected-revision", "6")

            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "validation", "--kind", "validation", "--expected-revision", "7")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "validation", "--expected-revision", "8")
            validator_manifest = self.empty_manifest(root, "g", "validation", "validator")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--objective", "validate subject", "--profile", "Validator", "--actor-id", "actor-b", "--manifest", str(validator_manifest), "--verifies-run-id", "subject", "--expected-revision", "9")
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--expected-revision", "10")
            validator_result = self.write_result(root, "validation", "validator", "succeeded", verifies_run_id="subject", verdict="accept")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--run-id", "validator", "--result", str(validator_result), "--expected-revision", "11")
            self.run_cli(root, "accept", "record", "--goal-id", "g", "--validator-run-id", "validator", "--subject-run-id", "subject", "--verdict", "accept", "--expected-revision", "12")
            outputs = self.run_cli(root, "outputs", "--goal-id", "g")
            self.assertEqual([item["path"] for item in outputs["outputs"]], ["accepted/report.md"])
            self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "validation", "--status", "succeeded", "--expected-revision", "13")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "completed", "--kind", "completed", "--expected-revision", "14")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "completed", "--expected-revision", "15")
            self.assertEqual(self.run_cli(root, "recover", "--goal-id", "g")["goal_status"], "completed")

    def prepare_assured_delivery(self, root: Path, *, record_validation: bool = True, create_snapshot: bool = True, include_input: bool = False, claimed_artifact: bool = False) -> tuple[str, int]:
        self.initialize(root)
        self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "assured output", "--expected-revision", "0")
        self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
        self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
        inputs = []
        if include_input:
            (root / "source.txt").write_text("source\n", encoding="utf-8")
            inputs = [{"path": "source.txt", "sha256": gf.sha256_file(root / "source.txt"), "bytes": (root / "source.txt").stat().st_size, "reason": "source"}]
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "impl", "run_id": "delivery",
            "project_root_identity": gf.project_identity(root), "artifact_root": ".codex-runtime/artifacts/g/impl/delivery",
            "limits": {"max_files": 3, "max_total_bytes": 1024}, "inputs": inputs,
            "outputs": [{"path": "paper.md", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
        }
        manifest_path = root / "delivery-manifest.json"; manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "delivery", "--objective", "write paper", "--profile", "Executor", "--actor-id", "author-session", "--manifest", str(manifest_path), "--expected-revision", "3")
        self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "impl", "--run-id", "delivery", "--expected-revision", "4")
        (root / "paper.md").write_text("reviewed content\n", encoding="utf-8")
        artifacts = []
        if claimed_artifact:
            (root / "claim.txt").write_text("claimed\n", encoding="utf-8")
            artifacts = ["claim.txt"]
        result = {"schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g", "stage_id": "impl", "run_id": "delivery", "status": "succeeded", "summary": ["paper written"], "findings": [], "artifacts": artifacts, "blockers": [], "checks": [], "next_step": "validate"}
        result_path = root / "delivery-result.json"; result_path.write_text(json.dumps(result), encoding="utf-8")
        self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--run-id", "delivery", "--result", str(result_path), "--expected-revision", "5")
        if not record_validation:
            return "", 6
        evidence_paths = sorted(["paper.md"] + (["source.txt"] if include_input else []) + (["claim.txt"] if claimed_artifact else []))
        command_path = root / "validation-command.json"
        command_path.write_text(json.dumps({"argv": [sys.executable, "-c", "from pathlib import Path; assert Path('paper.md').read_text(encoding='utf-8')"], "evidence": evidence_paths}), encoding="utf-8")
        validation = self.run_cli(root, "assurance", "validation-run", "--goal-id", "g", "--run-id", "delivery", "--check-id", "compile", "--command-file", str(command_path), "--expected-revision", "6")
        self.assertTrue(validation["validation_passed"])
        self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--status", "succeeded", "--expected-revision", "7")
        if not create_snapshot:
            return "", 8
        snapshot = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", "8")
        return snapshot["snapshot_sha256"], 9

    def assessment_record(self, root: Path, snapshot: str, *, actor: str = "model-session", kind: str = "full", verdict: str = "accept", findings: list | None = None) -> Path:
        runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
        binding = next(item for item in goal["assurance"]["snapshots"] if item["sha256"] == snapshot)
        snapshot_record = runtime.bound_object(binding["ref"], binding["sha256"])
        coverage = {"run_ids": sorted(item["run_id"] for item in snapshot_record["runs"]), "paths": sorted(item["path"] for item in snapshot_record["files"])}
        record = {
            "schema_version": 1, "record_type": "goalflow_assessment", "goal_id": "g", "snapshot_sha256": snapshot,
            "assessment_kind": kind, "assessor": {"type": "model", "actor_id": actor, "identity_assertion": "self_attested_unverified"},
            "authority": "advisory", "assurance_level": "advisory_self_attested", "findings": findings or [], "coverage": coverage,
            "limitations": ["identity is not host-authenticated"], "verdict": verdict,
        }
        path = root / f"assessment-{actor}-{kind}.json"; path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def approval_record(self, root: Path, snapshot: str, **updates) -> Path:
        record = {
            "schema_version": 1, "record_type": "goalflow_approval", "goal_id": "g", "snapshot_sha256": snapshot,
            "approver": {"type": "human", "actor_id": "author-assertion", "role": "author", "identity_assertion": "self_attested_unverified"},
            "authority": "final", "assurance_level": "final_human_self_attestation", "decision": "approve", "statement": "I self-attest approval of this exact snapshot.",
            "separation_claim": {"claimed_separate": True, "assurance_level": "self_attested_unverified"},
        }
        record.update(updates)
        path = root / "approval.json"; path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def test_assurance_happy_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot, revision = self.prepare_assured_delivery(root)
            assessment = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot)
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "done", "--kind", "completed", "--expected-revision", str(revision + 2))
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "done", "--expected-revision", str(revision + 3))
            recovery = self.run_cli(root, "recover", "--goal-id", "g", "--compact")
            self.assertEqual(recovery["goal_status"], "completed")
            self.assertEqual(recovery["next_action"], "start_new_host_task")
            self.assertIsNone(recovery["current_run"])
            self.assertLessEqual(len(gf.canonical_bytes(recovery)), gf.MAX_RECOVERY_BYTES)
            self.assertNotIn(".codex-runtime/artifacts", json.dumps(recovery))

    def test_outputs_uses_only_approved_v2_snapshot_deliverables(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot, revision = self.prepare_assured_delivery(root, include_input=True, claimed_artifact=True)
            assessment = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot)
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))

            view = self.run_cli(root, "outputs", "--goal-id", "g")
            self.assertEqual([item["path"] for item in view["outputs"]], ["paper.md"])
            self.assertEqual(view["outputs"][0]["sha256"], gf.sha256_file(root / "paper.md"))
            self.assertEqual((view["count"], view["total"], view["has_more"]), (1, 1, False))
            self.assertLessEqual(len(gf.canonical_bytes(view)), gf.MAX_OUTPUT_PAGE_BYTES)

            (root / "paper.md").write_text("drifted after approval\n", encoding="utf-8")
            failed = self.run_cli(root, "outputs", "--goal-id", "g", expected=2)
            self.assertIn("snapshot files changed", failed["stderr"])

    def test_assurance_rejects_empty_dummy_and_premature_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "bounded", "--assurance-profile", "paper-review-v1", "--expected-revision", "0")
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
            manifest = self.empty_manifest(root, "g", "impl", "dummy")
            failed = self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "dummy", "--objective", "dummy", "--profile", "Executor", "--actor-id", "a", "--manifest", str(manifest), "--expected-revision", "3", expected=2)
            self.assertIn("non-empty manifest scope", failed["stderr"])
            manifest_payload = json.loads(manifest.read_text(encoding="utf-8")); manifest_payload["outputs"] = [{"path": "paper.md", "kind": "project_deliverable"}]
            manifest.write_text(json.dumps(manifest_payload), encoding="utf-8")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "dummy", "--objective", "real scope", "--profile", "Executor", "--actor-id", "a", "--manifest", str(manifest), "--expected-revision", "3")
            checks = root / "premature-checks.json"; checks.write_text(json.dumps({"checks": []}), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "validation-record", "--goal-id", "g", "--run-id", "dummy", "--checks", str(checks), "--expected-revision", "4", expected=2)
            self.assertIn("ready Run Result", failed["stderr"])

    def test_assurance_rejects_missing_or_false_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, revision = self.prepare_assured_delivery(root, record_validation=False)
            empty = root / "empty-checks.json"; empty.write_text(json.dumps({"checks": []}), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "validation-record", "--goal-id", "g", "--run-id", "delivery", "--checks", str(empty), "--expected-revision", str(revision), expected=2)
            self.assertIn("non-empty checks", failed["stderr"])
            false_evidence = {"checks": [{"id": "compile", "status": "passed", "exit_code": 0, "evidence": [{"path": "paper.md", "sha256": "0" * 64, "bytes": (root / "paper.md").stat().st_size}]}]}
            false_path = root / "false-checks.json"; false_path.write_text(json.dumps(false_evidence), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "validation-record", "--goal-id", "g", "--run-id", "delivery", "--checks", str(false_path), "--expected-revision", str(revision), expected=2)
            self.assertIn("does not match", failed["stderr"])

    def test_assessment_before_snapshot_and_model_approval_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, revision = self.prepare_assured_delivery(root, create_snapshot=False)
            early = root / "early-assessment.json"
            early.write_text(json.dumps({"schema_version": 1, "record_type": "goalflow_assessment", "goal_id": "g", "snapshot_sha256": "0" * 64, "assessment_kind": "full", "assessor": {"type": "model", "actor_id": "model-session", "identity_assertion": "self_attested_unverified"}, "authority": "advisory", "assurance_level": "advisory_self_attested", "findings": [], "coverage": {"run_ids": ["delivery"], "paths": ["paper.md"]}, "limitations": ["unverified"], "verdict": "accept"}), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(early), "--expected-revision", str(revision), expected=2)
            self.assertIn("explicit Goal snapshot", failed["stderr"])
            snapshot_result = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision))
            snapshot = snapshot_result["snapshot_sha256"]
            assessment = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision + 1))
            approval = self.approval_record(root, snapshot, approver={"type": "model", "actor_id": "other-model", "role": "author", "identity_assertion": "self_attested_unverified"})
            failed = self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 2), expected=2)
            self.assertIn("human approver self-attestation", failed["stderr"])

    def test_snapshot_change_invalidates_old_assessment_and_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot, revision = self.prepare_assured_delivery(root)
            assessment = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot)
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "done", "--kind", "completed", "--expected-revision", str(revision + 2))
            (root / "paper.md").write_text("changed after approval\n", encoding="utf-8")
            failed = self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "done", "--expected-revision", str(revision + 3), expected=2)
            self.assertIn("snapshot files changed", failed["stderr"])

    def test_nested_content_addressed_object_tamper_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.prepare_assured_delivery(root)
            runtime = gf.Runtime(root); state = runtime.load(); goal = runtime.goal(state, "g")
            manifest_path = runtime.runtime / goal["runs"]["delivery"]["manifest_ref"]
            manifest_path.write_text("{}\n", encoding="utf-8")
            failed = self.run_cli(root, "validate", expected=2)
            self.assertIn("bound object hash mismatch", failed["stderr"])

    def test_targeted_reassessment_exact_delta_and_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot, revision = self.prepare_assured_delivery(root)
            full = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(full), "--expected-revision", str(revision))
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "revision", "--kind", "implementation", "--supersedes", "impl", "--expected-revision", str(revision + 1))
            self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "revision", "--expected-revision", str(revision + 2))
            manifest = {
                "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "revision", "run_id": "delivery2",
                "project_root_identity": gf.project_identity(root), "artifact_root": ".codex-runtime/artifacts/g/revision/delivery2",
                "limits": {"max_files": 1, "max_total_bytes": 1}, "inputs": [],
                "outputs": [{"path": "paper.md", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
            }
            manifest_path = root / "delivery2-manifest.json"; manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.run_cli(root, "run", "prepare", "--goal-id", "g", "--stage-id", "revision", "--run-id", "delivery2", "--objective", "revise", "--profile", "Executor", "--actor-id", "author-session", "--manifest", str(manifest_path), "--retry-of", "delivery", "--expected-revision", str(revision + 3))
            self.run_cli(root, "run", "start", "--goal-id", "g", "--stage-id", "revision", "--run-id", "delivery2", "--expected-revision", str(revision + 4))
            (root / "paper.md").write_text("targeted revision\n", encoding="utf-8")
            result = {"schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g", "stage_id": "revision", "run_id": "delivery2", "status": "succeeded", "summary": ["revised"], "findings": [], "artifacts": [], "blockers": [], "checks": [], "next_step": "validate"}
            result_path = root / "delivery2-result.json"; result_path.write_text(json.dumps(result), encoding="utf-8")
            self.run_cli(root, "run", "checkpoint", "--goal-id", "g", "--stage-id", "revision", "--run-id", "delivery2", "--result", str(result_path), "--expected-revision", str(revision + 5))
            command = root / "delivery2-command.json"; command.write_text(json.dumps({"argv": [sys.executable, "-c", "from pathlib import Path; assert Path('paper.md').exists()"], "evidence": ["paper.md"]}), encoding="utf-8")
            self.run_cli(root, "assurance", "validation-run", "--goal-id", "g", "--run-id", "delivery2", "--check-id", "compile", "--command-file", str(command), "--expected-revision", str(revision + 6))
            self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "revision", "--status", "succeeded", "--expected-revision", str(revision + 7))
            child = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision + 8))["snapshot_sha256"]
            for offset in range(4):
                targeted = {
                    "schema_version": 1, "record_type": "goalflow_assessment", "goal_id": "g", "snapshot_sha256": child,
                    "assessment_kind": "targeted", "assessor": {"type": "model", "actor_id": f"targeted-{offset}", "identity_assertion": "self_attested_unverified"},
                    "authority": "advisory", "assurance_level": "advisory_self_attested", "findings": [], "coverage": {"run_ids": ["delivery", "delivery2"], "paths": ["paper.md"]},
                    "limitations": ["delta only"], "verdict": "accept",
                }
                path = root / f"targeted-{offset}.json"; path.write_text(json.dumps(targeted), encoding="utf-8")
                self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(path), "--expected-revision", str(revision + 9 + offset))
            fifth = root / "targeted-4.json"; targeted["assessor"]["actor_id"] = "targeted-4"; fifth.write_text(json.dumps(targeted), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(fifth), "--expected-revision", str(revision + 13), expected=2)
            self.assertIn("targeted reassessment budget exhausted", failed["stderr"])

    def test_full_assessment_budget_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot, revision = self.prepare_assured_delivery(root)
            for offset, actor in enumerate(("model-a", "model-b")):
                record = self.assessment_record(root, snapshot, actor=actor)
                self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(record), "--expected-revision", str(revision + offset))
            third = self.assessment_record(root, snapshot, actor="model-c")
            failed = self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(third), "--expected-revision", str(revision + 2), expected=2)
            self.assertIn("budget exhausted", failed["stderr"])


    def test_new_goal_cannot_silently_downgrade_and_profile_is_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.initialize(root)
            self.run_cli(root, "goal", "create", "--goal-id", "g", "--objective", "safe default", "--expected-revision", "0")
            runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
            self.assertEqual(goal["format_version"], 2)
            self.assertEqual(goal["assurance"]["policy"]["profile"], "paper-review-v1")
            failed = self.run_cli(root, "goal", "create-legacy", "--goal-id", "legacy", "--objective", "compat", "--expected-revision", "1", expected=2)
            self.assertIn("compatibility-confirm", failed["stderr"])
            spoof = gf.paper_assurance_policy(); spoof["validation"]["required"] = False
            spoof_path = root / "spoof.json"; spoof_path.write_text(json.dumps(spoof), encoding="utf-8")
            failed = self.run_cli(root, "goal", "create", "--goal-id", "spoof", "--objective", "bad", "--assurance-policy", str(spoof_path), "--expected-revision", "1", expected=2)
            self.assertIn("cannot be overridden", failed["stderr"])
            self.run_cli(root, "goal", "create-legacy", "--goal-id", "legacy", "--objective", "compat", "--compatibility-confirm", "legacy-v1", "--expected-revision", "1")
            implicit = subprocess.run([sys.executable, str(CLI), "--project-root", str(root), "recover", "--goal-id", "legacy"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(implicit.returncode, 2)
            self.assertIn("explicit compatibility", implicit.stderr)
            self.assertEqual(self.run_cli(root, "recover", "--goal-id", "legacy")["goal_id"], "legacy")

    def test_policy_rejects_unsatisfiable_and_unavailable_verified_identity(self):
        policy = gf.paper_assurance_policy()
        policy["profile"] = "custom"
        policy["budget"]["max_full_assessments"] = 0
        policy = gf.normalize_policy_profile(policy)
        with self.assertRaisesRegex(gf.GoalFlowError, "unsatisfiable"):
            gf.validate_assurance_policy(policy)
        policy = gf.paper_assurance_policy()
        policy["profile"] = "custom"
        policy["approval"]["identity_requirement"] = "verified"
        policy = gf.normalize_policy_profile(policy)
        with self.assertRaisesRegex(gf.GoalFlowError, "trusted host identity provider"):
            gf.validate_assurance_policy(policy)

    def test_approval_approve_then_reject_invalidates_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); snapshot, revision = self.prepare_assured_delivery(root)
            assessment = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot)
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))
            rejection = self.approval_record(root, snapshot, decision="reject", statement="I reject this exact snapshot.")
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(rejection), "--expected-revision", str(revision + 2))
            runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
            records = gf.assurance_objects(goal, runtime, "approvals")
            self.assertEqual(records[-1]["supersedes_sha256"], goal["assurance"]["approvals"][-2]["sha256"])
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "done", "--kind", "completed", "--expected-revision", str(revision + 3))
            failed = self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "done", "--expected-revision", str(revision + 4), expected=2)
            self.assertIn("latest final self-attestation", failed["stderr"])

    def test_assessment_accept_then_revise_invalidates_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); snapshot, revision = self.prepare_assured_delivery(root)
            accepted = self.assessment_record(root, snapshot)
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(accepted), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot)
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))
            revised = self.assessment_record(root, snapshot, verdict="revise")
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(revised), "--expected-revision", str(revision + 2))
            self.run_cli(root, "stage", "append", "--goal-id", "g", "--stage-id", "done", "--kind", "completed", "--expected-revision", str(revision + 3))
            failed = self.run_cli(root, "stage", "activate", "--goal-id", "g", "--stage-id", "done", "--expected-revision", str(revision + 4), expected=2)
            self.assertIn("current accepted assessment", failed["stderr"])

    def test_manifest_input_drift_is_authoritatively_reverified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.prepare_assured_delivery(root, include_input=True)
            (root / "source.txt").write_text("drifted\n", encoding="utf-8")
            failed = self.run_cli(root, "validate", expected=2)
            self.assertIn("manifest input drifted", failed["stderr"])

    def test_claimed_artifacts_are_in_snapshot_and_reverified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); snapshot, _ = self.prepare_assured_delivery(root, claimed_artifact=True)
            runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
            binding = next(item for item in goal["assurance"]["snapshots"] if item["sha256"] == snapshot)
            record = runtime.bound_object(binding["ref"], binding["sha256"])
            claimed = next(item for item in record["files"] if item["path"] == "claim.txt")
            self.assertIn("claimed_artifact", claimed["roles"])
            (root / "claim.txt").write_text("changed\n", encoding="utf-8")
            self.assertIn("snapshot files changed", self.run_cli(root, "validate", expected=2)["stderr"])

    def test_git_is_not_recorded_as_gate_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", str(root)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
            (root / "seed.txt").write_text("one\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "seed.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "seed"], check=True, stdout=subprocess.DEVNULL)
            snapshot, _ = self.prepare_assured_delivery(root)
            runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
            binding = next(item for item in goal["assurance"]["snapshots"] if item["sha256"] == snapshot)
            record = runtime.bound_object(binding["ref"], binding["sha256"])
            self.assertNotIn("git", record)
            (root / "seed.txt").write_text("two\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "seed.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-m", "unscoped"], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(self.run_cli(root, "validate")["status"], "valid")

    def test_self_attested_validation_does_not_satisfy_default_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); _, revision = self.prepare_assured_delivery(root, record_validation=False)
            evidence = {"path": "paper.md", "sha256": gf.sha256_file(root / "paper.md"), "bytes": (root / "paper.md").stat().st_size}
            path = root / "claimed-check.json"; path.write_text(json.dumps({"checks": [{"id": "claim", "status": "passed", "exit_code": 0, "evidence": [evidence]}]}), encoding="utf-8")
            response = self.run_cli(root, "assurance", "validation-record", "--goal-id", "g", "--run-id", "delivery", "--checks", str(path), "--expected-revision", str(revision))
            self.assertFalse(response["validation_passed"])
            self.run_cli(root, "stage", "checkpoint", "--goal-id", "g", "--stage-id", "impl", "--status", "succeeded", "--expected-revision", str(revision + 1))
            failed = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision + 2), expected=2)
            self.assertIn("tool validation", failed["stderr"])

    def test_open_major_finding_cannot_accept_and_coverage_is_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); snapshot, revision = self.prepare_assured_delivery(root)
            finding = [{"id": "major-1", "severity": "major", "summary": "unresolved", "status": "open"}]
            record = self.assessment_record(root, snapshot, findings=finding)
            failed = self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(record), "--expected-revision", str(revision), expected=2)
            self.assertIn("open blocker or major", failed["stderr"])
            payload = json.loads(record.read_text()); payload["findings"] = []; payload["coverage"]["paths"] = []
            record.write_text(json.dumps(payload), encoding="utf-8")
            failed = self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(record), "--expected-revision", str(revision), expected=2)
            self.assertIn("cover every snapshot", failed["stderr"])

    def test_identity_records_are_honest_self_attestations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); snapshot, revision = self.prepare_assured_delivery(root)
            assessment = self.assessment_record(root, snapshot, actor="same-label")
            self.run_cli(root, "assurance", "assessment-record", "--goal-id", "g", "--record", str(assessment), "--expected-revision", str(revision))
            approval = self.approval_record(root, snapshot, approver={"type": "human", "actor_id": "same-label", "role": "author", "identity_assertion": "self_attested_unverified"})
            self.run_cli(root, "assurance", "approval-record", "--goal-id", "g", "--record", str(approval), "--expected-revision", str(revision + 1))
            runtime = gf.Runtime(root); goal = runtime.goal(runtime.load(), "g")
            final = gf.assurance_objects(goal, runtime, "approvals")[-1]
            self.assertEqual(final["assurance_level"], "final_human_self_attestation")
            self.assertEqual(final["separation_claim"]["assurance_level"], "self_attested_unverified")

    def test_symlink_alias_and_size_limits_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / "real.txt").write_text("x", encoding="utf-8")
            link = root / "link.txt"
            try:
                link.symlink_to(root / "real.txt")
            except OSError:
                link = None
            if link is not None:
                with self.assertRaisesRegex(gf.GoalFlowError, "symlink/reparse"):
                    gf.secure_file_observation(root, "link.txt")
            for bad in ("file.txt:stream", "CON", "name. ", "dir/name."):
                with self.assertRaises(gf.GoalFlowError):
                    gf.safe_relative(bad)
            large = root / "large.bin"
            with large.open("wb") as handle:
                handle.seek(gf.MAX_SINGLE_SCOPED_FILE_BYTES)
                handle.write(b"x")
            with self.assertRaisesRegex(gf.GoalFlowError, "exceeds"):
                gf.secure_file_observation(root, "large.bin")
            with self.assertRaisesRegex(gf.GoalFlowError, "case aliases"):
                gf.require_unique_paths(["A.txt", "a.txt"], "test")
            _, _, output_limited, stdout, _ = gf.execute_bounded_process([sys.executable, "-c", f"import sys; sys.stdout.buffer.write(b'x'*{gf.MAX_VALIDATION_OUTPUT_BYTES + 65536})"], root)
            self.assertTrue(output_limited)
            self.assertTrue(stdout["truncated"])
            self.assertLessEqual(stdout["captured_bytes"], gf.MAX_VALIDATION_OUTPUT_BYTES)

    def test_runtime_root_and_critical_directory_aliases_fail_closed(self):
        def alias_directory(link: Path, target: Path) -> bool:
            if os.name == "nt":
                process = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
                return process.returncode == 0
            try:
                link.symlink_to(target, target_is_directory=True)
                return True
            except OSError:
                return False

        aliases_exercised = 0
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            external_root = base / "external-project"; external_root.mkdir()
            project = base / "project"; project.mkdir()
            self.initialize(external_root)
            if alias_directory(project / ".codex-runtime", external_root / ".codex-runtime"):
                aliases_exercised += 1
                failed = self.run_cli(project, "inspect", expected=2)
                self.assertRegex(failed["stderr"], "symlink/junction/reparse")

            root = base / "child-project"; root.mkdir(); self.initialize(root)
            objects = root / ".codex-runtime" / "objects"
            shutil.rmtree(objects)
            external_objects = base / "external-objects"; (external_objects / "sha256").mkdir(parents=True)
            if alias_directory(objects, external_objects):
                aliases_exercised += 1
                failed = self.run_cli(root, "inspect", expected=2)
                self.assertRegex(failed["stderr"], "symlink/junction/reparse")

            mutex_root = base / "mutex-project"; mutex_root.mkdir(); self.initialize(mutex_root)
            external_mutex = base / "external-mutex"; external_mutex.mkdir()
            if alias_directory(mutex_root / ".codex-runtime" / "mutation.lock", external_mutex):
                aliases_exercised += 1
                failed = self.run_cli(mutex_root, "inspect", expected=2)
                self.assertRegex(failed["stderr"], "symlink/junction/reparse")
        if aliases_exercised == 0:
            fake_stat = type("FakeStat", (), {"st_file_attributes": 0x400})()
            self.assertTrue(gf.is_reparse_stat(fake_stat))

    def test_runtime_state_symlink_and_reparse_detector_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.initialize(root)
            state = root / ".codex-runtime" / "state.json"
            external = root / "external-state.json"; external.write_bytes(state.read_bytes())
            state.unlink()
            try:
                state.symlink_to(external)
            except OSError:
                fake_stat = type("FakeStat", (), {"st_file_attributes": getattr(gf.stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)})()
                self.assertTrue(gf.is_reparse_stat(fake_stat))
            else:
                failed = self.run_cli(root, "inspect", expected=2)
                self.assertRegex(failed["stderr"], "symlink/junction/reparse")

    def test_fsync_dir_only_suppresses_explicit_windows_unsupported_errors(self):
        current = Path(".")
        with patch.object(gf.os, "open", side_effect=OSError(errno.EIO, "I/O failure")):
            with self.assertRaises(OSError):
                gf.fsync_dir(current)
        with patch.object(gf.os, "name", "nt"), patch.object(gf.os, "open", side_effect=OSError(errno.EACCES, "directory open unsupported")):
            gf.fsync_dir(current)
        with patch.object(gf.os, "open", return_value=99), patch.object(gf.os, "fsync", side_effect=OSError(errno.EIO, "sync failure")), patch.object(gf.os, "close"):
            with self.assertRaises(OSError):
                gf.fsync_dir(current)

    def test_unchanged_successor_snapshot_is_rejected_without_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, revision = self.prepare_assured_delivery(root)
            objects = root / ".codex-runtime" / "objects" / "sha256"
            before_objects = {item.name for item in objects.iterdir()}
            failed = self.run_cli(root, "assurance", "snapshot-create", "--goal-id", "g", "--expected-revision", str(revision), expected=2)
            self.assertIn("no substantive", failed["stderr"])
            self.assertEqual(self.run_cli(root, "inspect")["revision"], revision)
            self.assertEqual({item.name for item in objects.iterdir()}, before_objects)

    def test_safe_path_schema_cli_bidirectional_parity_and_policy_boundary(self):
        schema_names = ("run-manifest", "run-result", "runtime-index", "goal-snapshot", "assessment-record", "validation-record")
        path_schemas = [json.loads((PLUGIN / "assets/schemas" / f"{name}.schema.json").read_text())["$defs"]["path"] for name in schema_names]
        fixtures = {
            True: ("a", "a/b", "secret/x", "CONSOLE/report.txt", "résumé/final.md"),
            False: ("", "/absolute", "../escape", "a/../b", "a\\b", "a//b", "a/", "CON", "con.txt", "dir/PRN.log", "COM1", "dir/COM10.txt", "lpt9.bin", "file.txt:stream", "name. ", "dir/tail.", "control\nname"),
        }
        for expected, values in fixtures.items():
            for value in values:
                try:
                    gf.safe_relative(value)
                    cli_structural = True
                except gf.GoalFlowError:
                    cli_structural = False
                with self.subTest(path=value, expected=expected):
                    self.assertEqual(cli_structural, expected)
                    for path_schema in path_schemas:
                        self.assertEqual(schema_accepts(path_schema, value), expected)

        self.assertEqual(gf.normalize_cli_relative("a\\b"), "a/b")
        self.assertTrue(schema_accepts(path_schemas[0], "secret/x"))
        with self.assertRaisesRegex(gf.GoalFlowError, "scoped-path policy"):
            gf.enforce_scoped_path_policy("secret/x")

        zero = "0" * 64
        policy_fixture = {
            "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "s", "run_id": "r",
            "project_root_identity": "sha256:" + zero, "artifact_root": ".codex-runtime/artifacts/g/s/r",
            "limits": {"max_files": 1, "max_total_bytes": 1},
            "inputs": [{"path": "secret/x", "sha256": zero, "bytes": 1, "reason": "policy boundary"}],
            "outputs": [], "forbidden": ["secrets"], "context_exception": None,
        }
        manifest_schema = json.loads((PLUGIN / "assets/schemas/run-manifest.schema.json").read_text())
        self.assertTrue(schema_accepts(manifest_schema, policy_fixture))
        with self.assertRaisesRegex(gf.GoalFlowError, "scoped-path policy"):
            gf.validate_manifest(policy_fixture)
        self.assertIn("separate CLI scoped-path policy", manifest_schema["$defs"]["path"]["$comment"])

    def test_schema_cli_representative_fixture_parity(self):
        schemas = {name: json.loads((PLUGIN / "assets/schemas" / f"{name}.schema.json").read_text()) for name in ("run-manifest", "run-result", "run")}
        zero = "0" * 64
        manifest = {
            "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "s", "run_id": "r",
            "project_root_identity": "sha256:" + zero, "artifact_root": ".codex-runtime/artifacts/g/s/r",
            "limits": {"max_files": 2, "max_total_bytes": 10},
            "inputs": [{"path": "in.txt", "sha256": zero, "bytes": 1, "reason": "input"}],
            "outputs": [{"path": "out.txt", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
        }
        result = {
            "schema_version": 1, "record_type": "goalflow_run_result", "goal_id": "g", "stage_id": "s", "run_id": "r",
            "status": "succeeded", "summary": ["done"], "findings": [], "artifacts": ["out.txt"], "blockers": [],
            "checks": [{"id": "unit", "status": "passed", "exit_code": 0, "evidence_ref": "unit.log"}], "next_step": "review",
        }
        run = {
            "schema_version": 1, "record_type": "goalflow_run", "goal_id": "g", "stage_id": "s", "run_id": "r", "objective": "work",
            "profile": "Executor", "actor_id": "actor", "leaf_only": True, "writer": False, "status": "prepared", "revision": 0,
            "manifest_ref": f"objects/sha256/{zero}.json", "manifest_sha256": zero, "result_ref": None, "result_sha256": None,
            "retry_of": None, "verifies_run_id": None,
        }

        def cli_accepts(kind: str, value: dict) -> bool:
            try:
                if kind == "run-manifest":
                    gf.validate_manifest(value)
                elif kind == "run-result":
                    gf.validate_result(value)
                else:
                    stage = {"schema_version": 1, "record_type": "goalflow_stage", "goal_id": "g", "stage_id": "s", "kind": "implementation", "status": "pending", "revision": 0, "supersedes_stage_id": None, "run_ids": ["r"]}
                    goal = {"schema_version": 1, "record_type": "goalflow_goal", "goal_id": "g", "objective": "goal", "status": "draft", "revision": 0, "stage_order": ["s"], "stages": {"s": stage}, "runs": {"r": value}, "current_stage_id": None, "issues": []}
                    gf.validate_goal(goal, "g")
                return True
            except gf.GoalFlowError:
                return False

        cases = [("run-manifest", manifest), ("run-result", result), ("run", run)]
        invalid_updates = {
            "run-manifest": [("goal_id", "bad/id"), ("artifact_root", "artifacts/g/s/r")],
            "run-result": [("run_id", "bad/id"), ("artifacts", ["../escape"]), ("artifacts", ["CON"]), ("artifacts", ["a\\b"])],
            "run": [("actor_id", "bad/id"), ("result_ref", f"objects/sha256/{zero}.json")],
        }
        for kind, valid_fixture in cases:
            with self.subTest(kind=kind, validity="valid"):
                self.assertTrue(cli_accepts(kind, copy.deepcopy(valid_fixture)))
                self.assertTrue(schema_accepts(schemas[kind], copy.deepcopy(valid_fixture)))
            for field, replacement in invalid_updates[kind]:
                fixture = copy.deepcopy(valid_fixture); fixture[field] = replacement
                with self.subTest(kind=kind, field=field):
                    self.assertFalse(cli_accepts(kind, copy.deepcopy(fixture)))
                    self.assertFalse(schema_accepts(schemas[kind], copy.deepcopy(fixture)))

        projected_run = copy.deepcopy(run); projected_run["result_profile"] = "evidence"
        self.assertTrue(cli_accepts("run", projected_run))
        self.assertTrue(schema_accepts(schemas["run"], projected_run))
        invalid_profile_run = copy.deepcopy(run); invalid_profile_run["result_profile"] = "unbounded"
        self.assertFalse(cli_accepts("run", invalid_profile_run))
        self.assertFalse(schema_accepts(schemas["run"], invalid_profile_run))

        aggregate_only = copy.deepcopy(result); aggregate_only["summary"] = ["a" * 700, "b" * 700]
        self.assertTrue(schema_accepts(schemas["run-result"], aggregate_only))
        self.assertFalse(cli_accepts("run-result", aggregate_only))
        self.assertIn("conditional", schemas["run-result"]["$comment"])

    def test_schema_key_constraints_match_python_validation_source(self):
        policy_schema = json.loads((PLUGIN / "assets/schemas/assurance-policy.schema.json").read_text())
        assessment_schema = json.loads((PLUGIN / "assets/schemas/assessment-record.schema.json").read_text())
        snapshot_schema = json.loads((PLUGIN / "assets/schemas/goal-snapshot.schema.json").read_text())
        for name in ("run-manifest", "run-result", "run"):
            schema = json.loads((PLUGIN / "assets/schemas" / f"{name}.schema.json").read_text())
            self.assertEqual(schema["$defs"]["id"]["pattern"], gf.ID_PATTERN)
        for name in ("run-manifest", "run-result", "runtime-index", "goal-snapshot", "assessment-record", "validation-record"):
            schema = json.loads((PLUGIN / "assets/schemas" / f"{name}.schema.json").read_text())
            self.assertEqual(schema["$defs"]["path"], gf.safe_path_schema())
        self.assertTrue(policy_schema["properties"]["assessment"]["properties"]["assessor_types"]["uniqueItems"])
        self.assertEqual(set(assessment_schema["properties"]["findings"]["items"]["properties"]["severity"]["enum"]), gf.FINDING_SEVERITIES)
        self.assertEqual(set(assessment_schema["properties"]["findings"]["items"]["properties"]["status"]["enum"]), gf.FINDING_STATUSES)
        self.assertEqual(set(snapshot_schema["properties"]["files"]["items"]["properties"]["roles"]["items"]["enum"]), {"manifest_input", "project_deliverable", "run_artifact", "claimed_artifact"})
        duplicate = gf.paper_assurance_policy(); duplicate["profile"] = "custom"; duplicate["assessment"]["assessor_types"] = ["model", "model"]
        duplicate = gf.normalize_policy_profile(duplicate)
        with self.assertRaisesRegex(gf.GoalFlowError, "duplicate"):
            gf.validate_assurance_policy(duplicate)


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


class MigrationCutoverEndToEndTests(unittest.TestCase):
    def migration_fixture(self, root: Path, *, stage: bool = True) -> dict[str, object]:
        checkpoint = root / "plan" / "orchestration" / "state.json"
        route = root / "plan" / "routing.json"
        checkpoint.parent.mkdir(parents=True)
        route.parent.mkdir(parents=True, exist_ok=True)
        checkpoint_bytes = b'{"current_task":{"id":"legacy"}}\n'
        route_bytes = b'{"runtime":"legacy"}\n'
        checkpoint.write_bytes(checkpoint_bytes)
        route.write_bytes(route_bytes)
        snapshot = [{"path": "plan/orchestration/state.json"}, {"path": "plan/routing.json"}]
        _, h1 = gf.snapshot_observation(root, snapshot)
        plan = {
            "record_type": "goalflow_migration_plan",
            "migration_id": "m1",
            "project_root_identity": gf.project_identity(root),
            "legacy_snapshot": snapshot,
            "legacy_snapshot_sha256": h1,
            "legacy_checkpoint": "plan/orchestration/state.json",
            "routing": [{
                "path": "plan/routing.json",
                "before_sha256": gf.sha256_bytes(route_bytes),
                "after_text": '{"runtime":"goalflow"}\n',
            }],
        }
        plan_path = root / "migration-plan.json"
        plan_path.write_bytes(gf.canonical_bytes(plan))
        attestation = {
            "record_type": "goalflow_legacy_quiescence_attestation",
            "migration_id": "m1",
            "plan_sha256": gf.sha256_bytes(gf.canonical_bytes(plan)),
            "legacy_snapshot_sha256": h1,
        }
        attestation["attestation_sha256"] = gf.sha256_bytes(gf.canonical_bytes(attestation))
        attestation_path = root / "attestation.json"
        attestation_path.write_bytes(gf.canonical_bytes(attestation))
        common = {"project_root": str(root), "plan": str(plan_path), "attestation": str(attestation_path)}
        if stage:
            gf.command_migrate(Namespace(migrate_action="stage", **common))
            gf.command_migrate(Namespace(migrate_action="validate", **common))
        return {
            "common": common,
            "plan": plan,
            "checkpoint": checkpoint,
            "route": route,
            "checkpoint_bytes": checkpoint_bytes,
            "route_bytes": route_bytes,
        }

    def cutover(self, fixture: dict[str, object]) -> dict:
        common = fixture["common"]
        plan = fixture["plan"]
        assert isinstance(common, dict) and isinstance(plan, dict)
        return gf.command_migrate(Namespace(
            migrate_action="cutover",
            confirm_sha=gf.sha256_bytes(gf.canonical_bytes(plan)),
            **common,
        ))

    def assert_legacy_authority(self, root: Path, fixture: dict[str, object]) -> None:
        checkpoint = fixture["checkpoint"]
        route = fixture["route"]
        assert isinstance(checkpoint, Path) and isinstance(route, Path)
        self.assertFalse((root / ".codex-runtime").exists())
        self.assertEqual(checkpoint.read_bytes(), fixture["checkpoint_bytes"])
        self.assertEqual(route.read_bytes(), fixture["route_bytes"])

    def assert_goalflow_authority(self, root: Path, fixture: dict[str, object]) -> None:
        checkpoint = fixture["checkpoint"]
        route = fixture["route"]
        assert isinstance(checkpoint, Path) and isinstance(route, Path)
        self.assertTrue((root / ".codex-runtime").is_dir())
        self.assertEqual(json.loads(checkpoint.read_text())["status"], "revoked")
        self.assertEqual(route.read_text(), '{"runtime":"goalflow"}\n')
        self.assertEqual(gf.Runtime(root).load()["migration"]["status"], "active")

    def test_staging_rejects_source_identity_drift_after_h1(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            checkpoint = root / "plan" / "orchestration" / "state.json"
            route = root / "plan" / "routing.json"
            checkpoint.parent.mkdir(parents=True)
            route.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_text('{"legacy":true}\n')
            route.write_text('{"runtime":"legacy"}\n')
            snapshot = [{"path": "plan/orchestration/state.json"}, {"path": "plan/routing.json"}]
            _, h1 = gf.snapshot_observation(root, snapshot)
            plan = {
                "record_type": "goalflow_migration_plan", "migration_id": "m1",
                "project_root_identity": gf.project_identity(root), "legacy_snapshot": snapshot,
                "legacy_snapshot_sha256": h1, "legacy_checkpoint": snapshot[0]["path"],
                "routing": [{"path": snapshot[1]["path"], "before_sha256": gf.sha256_file(route), "after_text": "new\n"}],
            }
            plan_path = root / "plan.json"; plan_path.write_bytes(gf.canonical_bytes(plan))
            attestation = {"plan_sha256": gf.sha256_bytes(gf.canonical_bytes(plan)), "legacy_snapshot_sha256": h1}
            attestation["attestation_sha256"] = gf.sha256_bytes(gf.canonical_bytes(attestation))
            attestation_path = root / "attestation.json"; attestation_path.write_bytes(gf.canonical_bytes(attestation))
            changed = False

            def replace_after_h1(barrier: str) -> None:
                nonlocal changed
                if barrier == "stage_before_source_copy" and not changed:
                    changed = True
                    gf.atomic_write(checkpoint, checkpoint.read_bytes())

            with patch.object(gf, "migration_fault", side_effect=replace_after_h1), self.assertRaisesRegex(gf.GoalFlowError, "drifted after H1"):
                gf.command_migrate(Namespace(project_root=str(root), migrate_action="stage", plan=str(plan_path), attestation=str(attestation_path)))
            self.assertEqual(checkpoint.read_text(), '{"legacy":true}\n')
            self.assertFalse((root / ".codex-runtime").exists())

    def test_validate_rejects_tampered_staged_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = self.migration_fixture(root)
            staged = root / ".codex-runtime.tmp-m1" / "migration" / "legacy" / "plan" / "routing.json"
            gf.atomic_write(staged, b"tampered\n")
            common = fixture["common"]
            assert isinstance(common, dict)
            with self.assertRaisesRegex(gf.GoalFlowError, "does not match H1"):
                gf.command_migrate(Namespace(migrate_action="validate", **common))
            self.assert_legacy_authority(root, fixture)

    def test_staging_rejects_symlink_substitution_after_h1(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = self.migration_fixture(root, stage=False)
            checkpoint = fixture["checkpoint"]
            common = fixture["common"]
            assert isinstance(checkpoint, Path) and isinstance(common, dict)
            alternate = checkpoint.parent / "alternate.json"
            alternate.write_bytes(checkpoint.read_bytes())
            substituted = False

            def substitute(barrier: str) -> None:
                nonlocal substituted
                if barrier == "stage_before_source_copy" and not substituted:
                    substituted = True
                    checkpoint.unlink()
                    checkpoint.symlink_to(alternate.name)

            with patch.object(gf, "migration_fault", side_effect=substitute), self.assertRaisesRegex(gf.GoalFlowError, "migration source"):
                gf.command_migrate(Namespace(migrate_action="stage", **common))
            self.assertFalse((root / ".codex-runtime").exists())

    def test_restore_before_h2_race_is_detected_by_identity_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = self.migration_fixture(root)
            checkpoint = fixture["checkpoint"]
            assert isinstance(checkpoint, Path)
            raced = False

            def replace_and_restore(barrier: str) -> None:
                nonlocal raced
                if barrier == "cutover_before_h2" and not raced:
                    raced = True
                    original = checkpoint.read_bytes()
                    gf.atomic_write(checkpoint, b'{"transient":"replacement"}\n')
                    gf.atomic_write(checkpoint, original)

            with patch.object(gf, "migration_fault", side_effect=replace_and_restore), self.assertRaisesRegex(gf.GoalFlowError, "drift_before_commit"):
                self.cutover(fixture)
            self.assert_legacy_authority(root, fixture)

    def test_every_post_h2_prepublication_failure_rolls_back_and_retries(self):
        barriers = (
            "cutover_after_h2",
            "cutover_before_route_write",
            "cutover_after_route_write",
            "cutover_before_checkpoint_tombstone",
            "cutover_after_checkpoint_tombstone",
            "publication_before_rename",
            "publication_after_rename",
            "publication_after_validation",
        )
        for barrier in barriers:
            with self.subTest(barrier=barrier), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                fixture = self.migration_fixture(root)

                def inject(actual: str) -> None:
                    if actual == barrier:
                        raise RuntimeError(f"injected:{barrier}")

                with patch.object(gf, "migration_fault", side_effect=inject), self.assertRaisesRegex(RuntimeError, f"injected:{barrier}"):
                    self.cutover(fixture)
                self.assert_legacy_authority(root, fixture)
                self.assertEqual(self.cutover(fixture)["authority"], "goalflow")
                self.assert_goalflow_authority(root, fixture)

    def test_failure_after_durable_publication_is_single_authority_and_retry_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = self.migration_fixture(root)

            def inject(actual: str) -> None:
                if actual == "publication_after_fsync":
                    raise RuntimeError("injected:publication_after_fsync")

            with patch.object(gf, "migration_fault", side_effect=inject), self.assertRaisesRegex(gf.GoalFlowError, "committed durably"):
                self.cutover(fixture)
            self.assert_goalflow_authority(root, fixture)
            retried = self.cutover(fixture)
            self.assertTrue(retried["recovered"])
            self.assert_goalflow_authority(root, fixture)


if __name__ == "__main__":
    unittest.main()
