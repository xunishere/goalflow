from __future__ import annotations

import importlib.util
import json
import copy
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "scripts" / "taskflow.py"
SPEC = importlib.util.spec_from_file_location("taskflow_cli", CLI)
assert SPEC and SPEC.loader
tf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tf)


class TaskFlowTests(unittest.TestCase):
    def run_cli(self, root: Path, *args: str, expected: int = 0) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "--task-root", str(root), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        return json.loads(process.stdout) if process.stdout else {"stderr": process.stderr}

    def run_cli_discovered(self, workspace: Path, *args: str, expected: int = 0, env: dict[str, str] | None = None) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "--workspace", str(workspace), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=env,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        return json.loads(process.stdout) if process.stdout else {"stderr": process.stderr}

    def initialize(self, root: Path, task_id: str = "demo") -> Path:
        self.run_cli(root, "init", task_id, "--title", "Demo task", "--step", "Inspect", "--step", "Verify")
        return root / task_id

    def test_root_resolution_priority(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            explicit, source = tf.resolve_task_root(str(base / "explicit"), str(base))
            self.assertEqual((explicit, source), ((base / "explicit").resolve(), "explicit"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": str(base / "home")}, clear=False):
                selected, source = tf.resolve_task_root(None, str(base))
                self.assertEqual((selected, source), ((base / "home" / "tasks").resolve(), "GOALFLOW_HOME"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": ""}), mock.patch.object(tf, "find_git_root", return_value=base):
                selected, source = tf.resolve_task_root(None, str(base / "nested"))
                self.assertEqual((selected, source), (base / ".pi-tasks", "git-root"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": ""}), mock.patch.object(tf, "find_git_root", return_value=None):
                selected, source = tf.resolve_task_root(None, str(base))
                self.assertEqual((selected, source), (Path.home().resolve() / ".pi-tasks", "user-home"))

    def test_init_lifecycle_heartbeat_and_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            state = json.loads((task / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["schema_version"], 2)
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["workspace"]["resolution"], "explicit")
            self.assertFalse(tf.state_issues(state, task))
            blocked = self.run_cli(root, "update", "demo", "--status", "blocked", "--reason", "approval missing", "--next-action", "approve plan")
            self.assertEqual(blocked["status"], "blocked")
            self.run_cli(root, "update", "demo", "--status", "running")
            done = self.run_cli(root, "update", "demo", "--status", "done", "--summary", "Acceptance checks passed")
            self.assertEqual(done["status"], "done")
            invalid = self.run_cli(root, "update", "demo", "--status", "running", expected=2)
            self.assertIn("cannot update terminal task", invalid["stderr"])

    def test_step_artifact_registration_and_doctor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            self.run_cli(root, "step", "demo", "Inspect", "--status", "running")
            self.run_cli(root, "step", "demo", "Inspect", "--status", "done", "--note", "bounded observation")
            evidence = task / "artifacts" / "check.txt"
            evidence.write_text("test evidence\n", encoding="utf-8")
            self.run_cli(root, "artifact", "demo", "artifacts/check.txt", "--kind", "evidence", "--description", "test output")
            report = self.run_cli(root, "doctor")
            self.assertTrue(report["ok"])
            evidence.write_text("changed\n", encoding="utf-8")
            report = self.run_cli(root, "doctor", expected=1)
            self.assertIn("artifact_drift", {item["code"] for item in report["findings"]})
            (task / "artifacts" / "unregistered.txt").write_text("orphan", encoding="utf-8")
            report = self.run_cli(root, "doctor", expected=1)
            self.assertIn("orphan_artifact", {item["code"] for item in report["findings"]})

    def test_doctor_finds_missing_duplicate_stale_and_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = self.initialize(root, "first")
            second = self.initialize(root, "second")
            old = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            first_state = json.loads((first / "state.json").read_text())
            first_state["heartbeat_at"] = old
            tf.atomic_json(first / "state.json", first_state)
            second_state = json.loads((second / "state.json").read_text())
            second_state["task_id"] = "first"
            second_state.pop("summary")
            tf.atomic_json(second / "state.json", second_state)
            (root / "missing").mkdir()
            report = self.run_cli(root, "doctor", "--stale-after", "60", expected=1)
            codes = {item["code"] for item in report["findings"]}
            self.assertTrue({"missing_state", "duplicate_task_id", "stale_running", "schema"} <= codes)

    def test_lock_is_exclusive_and_not_stolen(self):
        with tempfile.TemporaryDirectory() as directory:
            task = Path(directory) / "task"
            task.mkdir()
            with tf.TaskLock(task, timeout=0.01):
                with self.assertRaises(tf.TaskFlowError):
                    with tf.TaskLock(task, timeout=0.01):
                        pass

    def test_migrate_defaults_to_dry_run_then_backs_up(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "legacy"
            (task / "artifacts").mkdir(parents=True)
            (task / "artifacts" / "note.txt").write_text("legacy evidence", encoding="utf-8")
            legacy = {
                "task_id": "legacy",
                "title": "Legacy task",
                "status": "active",
                "steps": {"inspect": {"status": "completed", "note": "done"}, "verify": "pending"},
                "artifacts": [".pi-tasks/legacy/artifacts/note.txt"],
                "summary": "",
                "custom_field": {"preserve": True},
                "error": None,
            }
            original = json.dumps(legacy, ensure_ascii=False, indent=2)
            (task / "state.json").write_text(original, encoding="utf-8")
            original_bytes = (task / "state.json").read_bytes()
            preview = self.run_cli(root, "migrate")
            self.assertEqual(preview["mode"], "dry-run")
            self.assertEqual(preview["results"][0]["status"], "dry_run")
            self.assertEqual((task / "state.json").read_text(encoding="utf-8"), original)
            applied = self.run_cli(root, "migrate", "--apply")
            self.assertEqual(applied["results"][0]["status"], "migrated")
            backups = list(task.glob("state.json.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original_bytes)
            migrated = json.loads((task / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], 2)
            self.assertEqual(migrated["status"], "running")
            self.assertIsInstance(migrated["steps"], list)
            self.assertEqual(migrated["artifacts"][0]["path"], "artifacts/note.txt")
            self.assertEqual(migrated["extensions"]["custom_field"], {"preserve": True})
            self.assertFalse(tf.state_issues(migrated, task))
            again = self.run_cli(root, "migrate", "--apply")
            self.assertEqual(again["results"][0]["status"], "unchanged")

    def test_migrate_apply_requires_explicit_task_root(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            discovered_root = base / "goalflow-home" / "tasks"
            task = discovered_root / "legacy"
            task.mkdir(parents=True)
            original = '{"task_id":"legacy","status":"active"}\n'
            (task / "state.json").write_text(original, encoding="utf-8")
            environment = os.environ.copy()
            environment["GOALFLOW_HOME"] = str(base / "goalflow-home")
            rejected = self.run_cli_discovered(base, "migrate", "--apply", expected=2, env=environment)
            self.assertIn("requires an explicit --task-root", rejected["stderr"])
            self.assertEqual((task / "state.json").read_text(encoding="utf-8"), original)
            self.assertFalse(list(task.glob("state.json.bak-*")))
            preview = self.run_cli_discovered(base, "migrate", env=environment)
            self.assertEqual(preview["mode"], "dry-run")
            self.assertEqual(Path(preview["task_root"]), discovered_root.resolve())
            self.assertEqual(preview["task_root_source"], "GOALFLOW_HOME")

    def test_terminal_tasks_reject_all_mutations_and_illegal_transitions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            evidence = task / "artifacts" / "late.txt"
            evidence.write_text("late evidence", encoding="utf-8")
            illegal = self.run_cli(root, "update", "demo", "--status", "blocked", "--reason", "wait", "--next-action", "review")
            self.assertEqual(illegal["old_status"], "running")
            rejected = self.run_cli(root, "update", "demo", "--status", "done", "--summary", "not allowed", expected=2)
            self.assertIn("illegal task transition: blocked -> done", rejected["stderr"])
            self.run_cli(root, "update", "demo", "--status", "failed", "--reason", "acceptance failed")
            before = (task / "state.json").read_bytes()
            commands = (
                ("heartbeat", "demo"),
                ("step", "demo", "Inspect", "--status", "done"),
                ("artifact", "demo", "artifacts/late.txt"),
                ("update", "demo", "--status", "failed", "--reason", "rewrite"),
                ("update", "demo", "--status", "running"),
            )
            for command in commands:
                with self.subTest(command=command):
                    result = self.run_cli(root, *command, expected=2)
                    self.assertIn("terminal task", result["stderr"])
                    self.assertEqual((task / "state.json").read_bytes(), before)

    def test_doctor_schema_alignment_for_critical_constraints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            baseline = json.loads((task / "state.json").read_text(encoding="utf-8"))
            artifact = {
                "path": "artifacts/evidence.txt", "kind": "evidence", "description": "",
                "registered_at": tf.now_iso(), "size_bytes": 0, "sha256": None, "extensions": {},
            }
            cases = []
            value = copy.deepcopy(baseline); value["steps"][0]["name"] = "   "; cases.append(("step name", value))
            value = copy.deepcopy(baseline); value["blocker"] = {"reason": "why", "next_action": "act", "since": tf.now_iso()}; cases.append(("blocker status", value))
            value = copy.deepcopy(baseline); value["status"] = "blocked"; value["blocker"] = {"reason": " ", "next_action": "act", "since": tf.now_iso()}; cases.append(("empty blocker", value))
            value = copy.deepcopy(baseline); value["status"] = "failed"; cases.append(("failed error", value))
            value = copy.deepcopy(baseline); value["error"] = {"code": " ", "message": "bad", "at": tf.now_iso()}; cases.append(("error status/content", value))
            for bad_size in (-1, True):
                value = copy.deepcopy(baseline); value["artifacts"] = [dict(artifact, size_bytes=bad_size)]; cases.append((f"size {bad_size!r}", value))
            for bad_path in ("artifacts/../escape.txt", "artifacts\\escape.txt"):
                value = copy.deepcopy(baseline); value["artifacts"] = [dict(artifact, path=bad_path)]; cases.append((bad_path, value))
            for label, value in cases:
                with self.subTest(case=label):
                    issues = tf.state_issues(value, task)
                    self.assertTrue(issues)
                    tf.atomic_json(task / "state.json", value)
                    report = self.run_cli(root, "doctor", expected=1)
                    self.assertIn("schema", {item["code"] for item in report["findings"]})
            tf.atomic_json(task / "state.json", baseline)

    def test_task_directory_links_are_rejected_by_every_command(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "root"
            external_root = base / "external"
            root.mkdir()
            external_task = self.initialize(external_root, "escape")
            (external_task / "artifacts" / "evidence.txt").write_text("outside", encoding="utf-8")
            linked_task = root / "escape"
            link_kind = "symlink"
            try:
                os.symlink(external_task, linked_task, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    self.skipTest("directory symlink creation is unavailable")
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(linked_task), str(external_task)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
                )
                if result.returncode != 0:
                    self.skipTest("neither directory symlink nor Windows junction creation is available")
                link_kind = "junction"
            try:
                commands = (
                    ("init", "escape", "--title", "overwrite"),
                    ("heartbeat", "escape"),
                    ("update", "escape", "--status", "failed", "--reason", "bad"),
                    ("step", "escape", "Inspect", "--status", "done"),
                    ("artifact", "escape", "artifacts/evidence.txt"),
                    ("status", "escape"),
                    ("migrate", "escape"),
                )
                for command in commands:
                    with self.subTest(link_kind=link_kind, command=command):
                        result = self.run_cli(root, *command, expected=2)
                        self.assertRegex(result["stderr"], r"link|reparse")
                status = self.run_cli(root, "status")
                self.assertEqual(status["tasks"][0]["status"], "unsafe_task_directory")
                report = self.run_cli(root, "doctor", expected=1)
                self.assertIn("unsafe_task_directory", {item["code"] for item in report["findings"]})
            finally:
                if linked_task.is_symlink():
                    linked_task.unlink()
                elif linked_task.exists():
                    os.rmdir(linked_task)

    def test_windows_reparse_attribute_is_fail_closed(self):
        class Metadata:
            st_mode = stat.S_IFDIR
            st_file_attributes = tf.FILE_ATTRIBUTE_REPARSE_POINT

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with mock.patch.object(Path, "lstat", return_value=Metadata()):
                self.assertTrue(tf.is_link_or_reparse(path))

    def test_update_old_status_is_captured_inside_locked_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)

            class InterleavingLock:
                def __init__(self, _task_directory):
                    pass

                def __enter__(self):
                    state = json.loads((task / "state.json").read_text(encoding="utf-8"))
                    state["status"] = "blocked"
                    state["blocker"] = {"reason": "concurrent wait", "next_action": "retry", "since": tf.now_iso()}
                    tf.atomic_json(task / "state.json", state)
                    return self

                def __exit__(self, *_args):
                    return None

            args = tf.build_parser().parse_args([
                "--task-root", str(root), "update", "demo", "--status", "failed", "--reason", "boom",
            ])
            with mock.patch.object(tf, "TaskLock", InterleavingLock):
                result, code = tf.dispatch(args)
            self.assertEqual(code, 0)
            self.assertEqual(result["old_status"], "blocked")
            self.assertEqual(result["status"], "failed")

    def test_durable_backup_flushes_and_fsyncs(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "state.json"
            destination = base / "state.json.bak"
            source.write_bytes(b"legacy-state\n")
            real_fsync = os.fsync
            with mock.patch.object(tf.os, "fsync", wraps=real_fsync) as fsync:
                tf.durable_backup(source, destination)
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            self.assertGreaterEqual(fsync.call_count, 1)

    def test_migration_backup_completes_before_state_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "legacy"
            task.mkdir()
            (task / "state.json").write_text('{"task_id":"legacy","status":"active"}\n', encoding="utf-8")
            events = []
            real_backup = tf.durable_backup
            real_atomic = tf.atomic_json

            def observed_backup(source, destination):
                real_backup(source, destination)
                events.append("backup-durable")

            def observed_atomic(path, value):
                if path.name == "state.json":
                    events.append("state-replace")
                real_atomic(path, value)

            args = mock.Mock(task_id=["legacy"], apply=True)
            with mock.patch.object(tf, "durable_backup", side_effect=observed_backup), mock.patch.object(tf, "atomic_json", side_effect=observed_atomic):
                tf.command_migrate(args, root.resolve(), "explicit")
            self.assertLess(events.index("backup-durable"), events.index("state-replace"))

    def test_schema_document_and_templates_are_safe_shape(self):
        schema = json.loads((REPO / "assets" / "task-state.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(schema["properties"]["schema_version"]["const"], 2)
        artifact_pattern = schema["$defs"]["artifact"]["properties"]["path"]["pattern"]
        self.assertIsNotNone(re.fullmatch(artifact_pattern, "artifacts/sub/evidence.txt"))
        for unsafe in ("artifacts/../escape", "artifacts/sub/../../escape", "artifacts\\escape"):
            self.assertIsNone(re.fullmatch(artifact_pattern, unsafe))
        self.assertEqual(schema["allOf"][0]["else"]["properties"]["blocker"]["type"], "null")
        self.assertEqual(schema["allOf"][1]["else"]["properties"]["error"]["type"], "null")
        for relative in (
            "templates/pi/AGENTS.md",
            "templates/pi/agents/executor.md",
            "templates/pi/agents/scout.md",
            "templates/pi/agents/remote-ops.md",
        ):
            self.assertTrue((REPO / relative).is_file())


if __name__ == "__main__":
    unittest.main()
