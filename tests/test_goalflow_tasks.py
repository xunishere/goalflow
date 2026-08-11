from __future__ import annotations

import importlib.util
import errno
import hashlib
import json
import math
import copy
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

UTC = timezone.utc


REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "scripts" / "goalflow.py"
TASK_MODULE = REPO / "scripts" / "goalflow_tasks.py"
SPEC = importlib.util.spec_from_file_location("goalflow_tasks", TASK_MODULE)
assert SPEC and SPEC.loader
tf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tf)


class GoalFlowTaskTests(unittest.TestCase):
    def run_cli(self, root: Path, *args: str, expected: int = 0) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "task", "--task-root", str(root), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        return json.loads(process.stdout) if process.stdout else {"stderr": process.stderr}

    def run_cli_discovered(self, workspace: Path, *args: str, expected: int = 0, env: dict[str, str] | None = None) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "task", "--workspace", str(workspace), *args],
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

    def run_goalflow(self, project: Path, *args: str, expected: int = 0) -> dict:
        process = subprocess.run(
            [sys.executable, str(CLI), "--project-root", str(project), *args],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        self.assertEqual(process.returncode, expected, process.stderr)
        return json.loads(process.stdout) if process.stdout else {"stderr": process.stderr}

    def initialize_runtime(self, project: Path) -> None:
        plan = self.run_goalflow(project, "init", "plan", "--runtime-id", "task-binding-test")
        plan_path = project / "init-plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.run_goalflow(project, "init", "apply", "--plan", str(plan_path), "--confirm-sha", plan["plan_sha256"])
        plan_path.unlink()

    def test_root_resolution_priority(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            explicit, source = tf.resolve_task_root(str(base / "explicit"), str(base), "auto")
            self.assertEqual((explicit, source), ((base / "explicit").resolve(), "explicit"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": str(base / "home")}, clear=False):
                selected, source = tf.resolve_task_root(None, str(base), "auto")
                self.assertEqual((selected, source), ((base / "home" / "tasks").resolve(), "GOALFLOW_HOME"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": "", "GOALFLOW_TASK_ROOT": "", "PI_CODING_AGENT": ""}), mock.patch.object(tf, "find_git_root", return_value=base):
                selected, source = tf.resolve_task_root(None, str(base / "nested"), "auto")
                self.assertEqual((selected, source), (base / ".pi-tasks", "git-root"))
            with mock.patch.dict(os.environ, {"GOALFLOW_HOME": "", "GOALFLOW_TASK_ROOT": "", "PI_CODING_AGENT": ""}), mock.patch.object(tf, "find_git_root", return_value=None):
                selected, source = tf.resolve_task_root(None, str(base), "auto")
                self.assertEqual((selected, source), (Path.home().resolve() / ".pi-tasks", "user-home"))

    def test_pi_codex_and_environment_root_strategies(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with mock.patch.dict(os.environ, {"GOALFLOW_TASK_ROOT": str(base / "configured"), "GOALFLOW_HOME": ""}):
                self.assertEqual(tf.resolve_task_root(None, str(base), "auto"), ((base / "configured").resolve(), "GOALFLOW_TASK_ROOT"))
            with mock.patch.dict(os.environ, {"GOALFLOW_TASK_ROOT": "", "GOALFLOW_HOME": ""}), mock.patch.object(tf, "find_git_root", return_value=base):
                self.assertEqual(tf.resolve_task_root(None, str(base), "pi"), (base / ".pi-tasks", "pi"))
                self.assertEqual(tf.resolve_task_root(None, str(base), "codex"), (base / ".pi-tasks", "codex-fallback-pi"))
            (base / ".codex-runtime").mkdir()
            with mock.patch.dict(os.environ, {"GOALFLOW_TASK_ROOT": "", "GOALFLOW_HOME": "", "PI_CODING_AGENT": ""}), mock.patch.object(tf, "find_git_root", return_value=base):
                self.assertEqual(tf.resolve_task_root(None, str(base), "auto"), (base / ".pi-tasks", "git-root"))
            (base / ".pi-tasks").mkdir()
            with mock.patch.dict(os.environ, {"GOALFLOW_TASK_ROOT": "", "GOALFLOW_HOME": "", "PI_CODING_AGENT": "true"}), mock.patch.object(tf, "find_git_root", return_value=base):
                self.assertEqual(tf.resolve_task_root(None, str(base), "auto"), (base / ".pi-tasks", "pi-existing"))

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
            for step_id in ("Inspect", "Verify"):
                self.run_cli(root, "step", "demo", step_id, "--status", "running")
                self.run_cli(root, "step", "demo", step_id, "--status", "done")
            done = self.run_cli(root, "update", "demo", "--status", "done", "--summary", "Acceptance checks passed")
            self.assertEqual(done["status"], "done")
            invalid = self.run_cli(root, "update", "demo", "--status", "running", expected=2)
            self.assertIn("cannot update terminal task", invalid["stderr"])

    def test_new_task_context_text_is_bounded_without_breaking_existing_v2_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            oversized = self.run_cli(
                root, "update", "demo", "--status", "running", "--summary",
                "x" * (tf.MAX_NEW_TASK_SUMMARY_BYTES + 1), expected=2,
            )
            self.assertIn("1200 UTF-8 bytes", oversized["stderr"])
            multiline = self.run_cli(
                root, "step", "demo", "Inspect", "--status", "running",
                "--note", "copied\ntranscript", expected=2,
            )
            self.assertIn("single-line", multiline["stderr"])

            state = json.loads((task / "state.json").read_text(encoding="utf-8"))
            state["summary"] = "legacy " + ("y" * 2000)
            tf.atomic_json(task / "state.json", state)
            self.assertFalse(tf.state_issues(state, task))
            self.assertTrue(self.run_cli(root, "status", "demo")["tasks"][0]["schema_valid"])

    def test_goal_stage_run_binding_and_task_done_does_not_bypass_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            project = base / "project"; project.mkdir()
            task_root = base / "tasks"
            self.initialize_runtime(project)
            self.run_goalflow(project, "goal", "create", "--goal-id", "g", "--objective", "deliver", "--expected-revision", "0")
            self.run_goalflow(project, "stage", "append", "--goal-id", "g", "--stage-id", "impl", "--kind", "implementation", "--expected-revision", "1")
            self.run_goalflow(project, "stage", "activate", "--goal-id", "g", "--stage-id", "impl", "--expected-revision", "2")
            manifest = {
                "schema_version": 1, "record_type": "goalflow_run_manifest", "goal_id": "g", "stage_id": "impl", "run_id": "worker",
                "project_root_identity": "sha256:" + hashlib.sha256(str(project.resolve()).encode()).hexdigest(),
                "artifact_root": ".codex-runtime/artifacts/g/impl/worker", "limits": {"max_files": 1, "max_total_bytes": 1},
                "inputs": [], "outputs": [{"path": "output.txt", "kind": "project_deliverable"}], "forbidden": ["secrets"], "context_exception": None,
            }
            manifest_path = project / "manifest.json"; manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.run_goalflow(project, "run", "prepare", "--goal-id", "g", "--stage-id", "impl", "--run-id", "worker", "--objective", "work", "--profile", "Executor", "--actor-id", "pi-session", "--manifest", str(manifest_path), "--expected-revision", "3")
            created = self.run_goalflow(project, "task", "--task-root", str(task_root), "init", "bound", "--title", "Bound task", "--goal-id", "g", "--stage-id", "impl", "--run-id", "worker")
            self.assertEqual(created["status"], "initialized")
            state = json.loads((task_root / "bound" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual((state["goalflow"]["goal_id"], state["goalflow"]["stage_id"], state["goalflow"]["run_id"]), ("g", "impl", "worker"))
            self.run_goalflow(project, "task", "--task-root", str(task_root), "update", "bound", "--status", "done", "--summary", "execution finished")
            recovery = self.run_goalflow(project, "recover", "--goal-id", "g")
            self.assertEqual(recovery["goal_status"], "active")
            self.assertIn("worker", recovery["unfinished_run_ids"])
            self.assertTrue(self.run_goalflow(project, "task", "--task-root", str(task_root), "doctor")["ok"])
            state = json.loads((task_root / "bound" / "state.json").read_text(encoding="utf-8"))
            state["goalflow"]["run_id"] = "missing-run"
            tf.atomic_json(task_root / "bound" / "state.json", state)
            broken = self.run_goalflow(project, "task", "--task-root", str(task_root), "doctor", expected=1)
            self.assertIn("goalflow_binding", {item["code"] for item in broken["findings"]})

    def test_existing_v2_state_without_binding_remains_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            state = json.loads((task / "state.json").read_text(encoding="utf-8"))
            state.pop("goalflow")
            tf.atomic_json(task / "state.json", state)
            self.assertFalse(tf.state_issues(state, task))
            self.assertTrue(self.run_cli(root, "status", "demo")["tasks"][0]["schema_valid"])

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
                with self.assertRaises(tf.GoalFlowTaskError):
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
                def __init__(self, _task_directory, **_kwargs):
                    pass

                def __enter__(self):
                    state = json.loads((task / "state.json").read_text(encoding="utf-8"))
                    state["status"] = "blocked"
                    state["blocker"] = {"reason": "concurrent wait", "next_action": "retry", "since": tf.now_iso()}
                    tf.atomic_json(task / "state.json", state)
                    return self

                def __exit__(self, *_args):
                    return None

            args = mock.Mock(
                task_action="update", task_root=str(root), workspace=None, host="auto",
                task_id="demo", status="failed", reason="boom", next_action=None,
                error_code=None, summary=None,
            )
            with mock.patch.object(tf, "TaskLock", InterleavingLock):
                result, code = tf.dispatch_task(args)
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

    def test_secure_task_descriptor_survives_post_check_path_substitution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            original = (task / "state.json").read_bytes()
            outside = root / "outside"; outside.mkdir()
            (outside / "state.json").write_text('{"outside":true}\n', encoding="utf-8")
            moved = root / "moved-task"
            with tf.SecureTaskDirectory(task) as secured:
                task.rename(moved)
                task.symlink_to(outside, target_is_directory=True)
                self.assertEqual(tf._secure_read_file(secured.fd, "state.json", max_bytes=tf.MAX_STATE_JSON_BYTES, label="state.json"), original)
                replacement = json.loads(original)
                replacement["summary"] = "pinned descriptor write"
                tf.atomic_json(task / "state.json", replacement, directory_fd=secured.fd)
            self.assertEqual(json.loads((moved / "state.json").read_text())["summary"], "pinned descriptor write")
            self.assertEqual((outside / "state.json").read_text(), '{"outside":true}\n')

    def test_heartbeat_rejects_task_substitution_before_secure_open(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = self.initialize(root)
            original = (task / "state.json").read_bytes()
            outside = root / "outside" / task.name
            outside.mkdir(parents=True)
            (outside / "state.json").write_bytes(original)
            moved = root / "moved-task"
            real_open = tf.open_secure_directory
            substituted = False

            def substitute_then_open(path):
                nonlocal substituted
                if not substituted:
                    substituted = True
                    task.rename(moved)
                    task.symlink_to(outside, target_is_directory=True)
                return real_open(path)

            with mock.patch.object(tf, "open_secure_directory", side_effect=substitute_then_open):
                with self.assertRaisesRegex(tf.GoalFlowTaskError, "securely open task-store directory"):
                    tf.command_heartbeat(mock.Mock(task_id=task.name), root.resolve())
            self.assertEqual((moved / "state.json").read_bytes(), original)
            self.assertEqual((outside / "state.json").read_bytes(), original)

    def test_directory_fsync_propagates_non_windows_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(tf.os, "fsync", side_effect=OSError(errno.EIO, "I/O error")):
                with self.assertRaisesRegex(tf.GoalFlowTaskError, "cannot fsync directory"):
                    tf.fsync_dir(Path(directory))

    def test_migration_backup_completes_before_state_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "legacy"
            task.mkdir()
            (task / "state.json").write_text('{"task_id":"legacy","status":"active"}\n', encoding="utf-8")
            events = []
            real_backup = tf.durable_backup
            real_atomic = tf.atomic_json

            def observed_backup(source, destination, **kwargs):
                real_backup(source, destination, **kwargs)
                events.append("backup-durable")

            def observed_atomic(path, value, **kwargs):
                if path.name == "state.json":
                    events.append("state-replace")
                real_atomic(path, value, **kwargs)

            args = mock.Mock(task_id=["legacy"], apply=True)
            with mock.patch.object(tf, "durable_backup", side_effect=observed_backup), mock.patch.object(tf, "atomic_json", side_effect=observed_atomic):
                tf.command_migrate(args, root.resolve(), "explicit")
            self.assertLess(events.index("backup-durable"), events.index("state-replace"))

    def test_clean_codex_task_then_runtime_and_runtime_then_task_orders(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            task_first = base / "task-first"; task_first.mkdir()
            created = self.run_goalflow(task_first, "task", "--host", "codex", "init", "early", "--title", "before runtime")
            self.assertEqual(created["status"], "initialized")
            self.assertTrue((task_first / ".pi-tasks" / "early" / "state.json").is_file())
            self.assertFalse((task_first / ".codex-runtime").exists())
            self.initialize_runtime(task_first)
            self.assertTrue((task_first / ".codex-runtime" / "state.json").is_file())
            late = self.run_goalflow(task_first, "task", "--host", "codex", "init", "late", "--title", "after runtime")
            self.assertEqual(late["status"], "initialized")
            self.assertTrue((task_first / ".codex-runtime" / "tasks" / "late" / "state.json").is_file())

            runtime_first = base / "runtime-first"; runtime_first.mkdir()
            self.initialize_runtime(runtime_first)
            created = self.run_goalflow(runtime_first, "task", "--host", "codex", "init", "work", "--title", "runtime exists")
            self.assertEqual(created["status"], "initialized")
            self.assertTrue((runtime_first / ".codex-runtime" / "tasks" / "work" / "state.json").is_file())
            self.assertFalse((runtime_first / ".pi-tasks").exists())

    def test_pre_0_4_runtime_fixture_is_verified_for_codex_root(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            runtime = project / ".codex-runtime"
            (runtime / "objects" / "sha256").mkdir(parents=True)
            template = (REPO / "tests/fixtures/pre-0.4-codex-runtime/state.template.json").read_text(encoding="utf-8")
            identity = "sha256:" + hashlib.sha256(str(project.resolve()).encode()).hexdigest()
            (runtime / "state.json").write_text(template.replace("__PROJECT_ROOT_IDENTITY__", identity), encoding="utf-8")
            valid, detail = tf.valid_codex_runtime(project)
            self.assertTrue(valid, detail)
            selected, source = tf.resolve_task_root(None, str(project), "codex")
            self.assertEqual((selected, source), ((runtime / "tasks").resolve(), "codex"))

    def test_active_runtime_requires_every_bound_migration_path(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory); self.initialize_runtime(project)
            routing = project / "plan" / "orchestration" / "routing.json"
            routing.parent.mkdir(parents=True); routing.write_text('{"route":"bound"}\n', encoding="utf-8")
            state_path = project / ".codex-runtime" / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            relative = routing.relative_to(project).as_posix()
            state["migration"] = {
                "status": "active",
                "authority_binding": {
                    "migration_id": "migration-test",
                    "plan_sha256": hashlib.sha256(b"plan").hexdigest(),
                    "paths": [{"path": relative, "sha256": hashlib.sha256(routing.read_bytes()).hexdigest()}],
                },
                "mutation_count_since_cutover": 0,
            }
            state_path.write_text(json.dumps(state), encoding="utf-8")
            valid, detail = tf.valid_codex_runtime(project)
            self.assertTrue(valid, detail)
            routing.unlink()
            valid, detail = tf.valid_codex_runtime(project)
            self.assertFalse(valid)
            self.assertIn("migration binding", detail)

    def test_active_and_incident_runtime_reject_casefold_binding_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory); self.initialize_runtime(project)
            routing = project / "plan" / "routing.json"
            routing.parent.mkdir(parents=True); routing.write_text('{"route":"bound"}\n', encoding="utf-8")
            state_path = project / ".codex-runtime" / "state.json"
            for status in ("active", "incident"):
                with self.subTest(status=status):
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                    digest = hashlib.sha256(routing.read_bytes()).hexdigest()
                    state["migration"] = {
                        "status": status,
                        "authority_binding": {
                            "migration_id": "migration-test",
                            "plan_sha256": hashlib.sha256(b"plan").hexdigest(),
                            "paths": [
                                {"path": "plan/routing.json", "sha256": digest},
                                {"path": "plan/Routing.json", "sha256": digest},
                            ],
                        },
                        "mutation_count_since_cutover": 0,
                    }
                    state_path.write_text(json.dumps(state), encoding="utf-8")
                    valid, detail = tf.valid_codex_runtime(project)
                    self.assertFalse(valid)
                    self.assertIn("case-fold alias", detail)

    def test_runtime_authority_tree_is_byte_identical_across_task_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"; project.mkdir()
            self.initialize_runtime(project)
            runtime = project / ".codex-runtime"
            def authority_snapshot():
                return {path.relative_to(runtime).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(runtime.rglob("*")) if path.is_file()}
            before = authority_snapshot()
            task_root = project / ".pi-tasks"
            self.run_goalflow(project, "task", "--task-root", str(task_root), "init", "independent", "--title", "independent")
            self.run_goalflow(project, "task", "--task-root", str(task_root), "update", "independent", "--status", "done", "--summary", "closed")
            self.assertEqual(authority_snapshot(), before)

    def test_doctor_diagnoses_cross_process_held_and_crashed_locks_with_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            code = (
                "import sys,time; from pathlib import Path; "
                f"sys.path.insert(0,{str((REPO / 'scripts').resolve())!r}); import goalflow_tasks as t; "
                f"lock=t.TaskLock(Path({str(task)!r}),timeout=.1); lock.__enter__(); print('locked',flush=True); time.sleep(60)"
            )
            process = subprocess.Popen([sys.executable, "-c", code], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                self.assertEqual(process.stdout.readline().strip(), "locked")
                report = self.run_cli(root, "doctor", expected=1)
                held = next(item for item in report["findings"] if item["code"] == "state_lock_held")
                self.assertEqual(held["owner"]["pid"], process.pid)
            finally:
                process.kill(); process.wait(timeout=10)
                if process.stdout: process.stdout.close()
                if process.stderr: process.stderr.close()
            report = self.run_cli(root, "doctor", expected=1)
            held = next(item for item in report["findings"] if item["code"] == "state_lock_held")
            self.assertEqual(held["owner"]["pid"], process.pid)
            shutil.rmtree(task / ".state.lock")

            crash = (
                "import os,sys; from pathlib import Path; "
                f"sys.path.insert(0,{str((REPO / 'scripts').resolve())!r}); import goalflow_tasks as t; "
                f"t.TaskLock(Path({str(task)!r}),timeout=.1).__enter__(); os._exit(23)"
            )
            crashed = subprocess.run([sys.executable, "-c", crash], check=False)
            self.assertEqual(crashed.returncode, 23)
            report = self.run_cli(root, "doctor", expected=1)
            self.assertIn("state_lock_held", {item["code"] for item in report["findings"]})
            self.assertTrue((task / ".state.lock").is_dir(), "doctor must not auto-delete a crash lock")
            shutil.rmtree(task / ".state.lock")

    def test_lock_diagnostics_cover_malformed_unsafe_and_owned_signal_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            lock = task / ".state.lock"; lock.mkdir()
            report = self.run_cli(root, "doctor", expected=1)
            self.assertIn("malformed_state_lock", {item["code"] for item in report["findings"]})
            self.assertTrue(lock.exists())
            lock.rmdir()
            with mock.patch.object(tf, "is_link_or_reparse", side_effect=lambda path: path == lock):
                finding = tf.inspect_state_lock(task)
            self.assertEqual(finding["code"], "unsafe_state_lock")
            with tf.TaskLock(task, timeout=.1):
                handler = signal.getsignal(signal.SIGTERM)
                tf.install_signal_handlers(); handler = signal.getsignal(signal.SIGTERM)
                with self.assertRaises(SystemExit):
                    handler(signal.SIGTERM, None)
            self.assertFalse(lock.exists())

    def test_unpaired_surrogates_fail_closed_without_rewriting_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            state_path = task / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["title"] = "broken-\ud800-title"
            original = (json.dumps(state, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
            state_path.write_bytes(original)

            issues = tf.state_issues(state, task)
            self.assertTrue(any("unpaired Unicode surrogate" in issue for issue in issues))
            self.assertTrue(tf.extension_issues({"bad": "\ud800"}, "extensions"))
            with self.assertRaisesRegex(tf.GoalFlowTaskError, "unpaired Unicode surrogate"):
                tf.canonical_bytes(state)

            status = self.run_cli(root, "status", "demo")
            self.assertEqual(status["tasks"][0]["status"], "invalid_state")
            self.assertIn("unpaired Unicode surrogate", status["tasks"][0]["error"])
            report = self.run_cli(root, "doctor", expected=1)
            finding = next(item for item in report["findings"] if item["task_dir"] == "demo")
            self.assertEqual(finding["code"], "invalid_json")
            self.assertIn("unpaired Unicode surrogate", finding["detail"])
            for command in (("heartbeat", "demo"), ("migrate", "demo", "--apply")):
                with self.subTest(command=command):
                    result = self.run_cli(root, *command, expected=2)
                    self.assertNotIn("Traceback", result["stderr"])
                    self.assertIn("unpaired Unicode surrogate", result["stderr"])
                    self.assertEqual(state_path.read_bytes(), original)
                    self.assertFalse(list(task.glob("state.json.bak-*")))

            output = task / "atomic-target.json"
            output.write_bytes(b"original\n")
            with self.assertRaises(tf.GoalFlowTaskError):
                tf.atomic_json(output, state)
            self.assertEqual(output.read_bytes(), b"original\n")

            paired = tf.parse_json_object(b'{"value":"\\ud83d\\ude00"}', Path("paired.json"))
            self.assertEqual(paired["value"], "\U0001f600")
            self.assertEqual(json.loads(tf.canonical_bytes(paired)), paired)

    def test_nonfinite_json_is_rejected_deeply_and_doctor_aggregates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            originals: dict[str, bytes] = {}
            cases = {
                "nan": float("nan"),
                "infinity": float("inf"),
                "negative-infinity": float("-inf"),
            }
            for task_id, number in cases.items():
                task = self.initialize(root, task_id)
                state_path = task / "state.json"
                state = json.loads(state_path.read_text(encoding="utf-8"))
                state["extensions"] = {"outer": {"inner": [0, {"number": number}]}}
                original = (json.dumps(state, allow_nan=True, separators=(",", ":")) + "\n").encode("utf-8")
                state_path.write_bytes(original)
                originals[task_id] = original
                self.assertTrue(any("non-finite" in issue for issue in tf.state_issues(state, task)))
                self.assertTrue(any("non-finite" in issue for issue in tf.extension_issues(state["extensions"], "extensions")))

            overflow = self.initialize(root, "overflow")
            overflow_path = overflow / "state.json"
            overflow_state = json.loads(overflow_path.read_text(encoding="utf-8"))
            overflow_state["extensions"] = {"deep": {"number": 0}}
            overflow_bytes = (json.dumps(overflow_state, separators=(",", ":")) + "\n").replace('"number":0', '"number":1e999').encode("utf-8")
            overflow_path.write_bytes(overflow_bytes)
            originals["overflow"] = overflow_bytes

            report = self.run_cli(root, "doctor", expected=1)
            invalid = [item for item in report["findings"] if item["code"] == "invalid_json"]
            self.assertEqual({item["task_dir"] for item in invalid}, set(originals))
            self.assertTrue(all("Traceback" not in item["detail"] for item in invalid))

            for task_id, original in originals.items():
                with self.subTest(task_id=task_id):
                    status = self.run_cli(root, "status", task_id)["tasks"][0]
                    self.assertEqual(status["status"], "invalid_state")
                    self.assertFalse(status["schema_valid"])
                    failed = self.run_cli(root, "heartbeat", task_id, expected=2)
                    self.assertNotIn("Traceback", failed["stderr"])
                    self.assertEqual((root / task_id / "state.json").read_bytes(), original)

            target = root / "serialization.json"
            target.write_bytes(b"preserve\n")
            for number in (math.nan, math.inf, -math.inf):
                with self.subTest(serialization=repr(number)):
                    with self.assertRaisesRegex(tf.GoalFlowTaskError, "non-finite"):
                        tf.atomic_json(target, {"extensions": {"deep": [number]}})
                    self.assertEqual(target.read_bytes(), b"preserve\n")

    def test_resource_budgets_fail_closed_and_doctor_is_structured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            (task / "state.json").write_bytes(b"{" + b"x" * tf.MAX_STATE_JSON_BYTES + b"}")
            status = self.run_cli(root, "status", "demo")
            self.assertFalse(status["tasks"][0]["schema_valid"])
            self.assertIn("exceeds", status["tasks"][0]["error"])
            report = self.run_cli(root, "doctor", expected=1)
            self.assertIn("invalid_json", {item["code"] for item in report["findings"]})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            state = json.loads((task / "state.json").read_text())
            nested = {}; cursor = nested
            for _ in range(tf.MAX_EXTENSION_DEPTH + 2):
                cursor["x"] = {}; cursor = cursor["x"]
            state["extensions"] = nested
            self.assertTrue(any("nesting depth" in issue for issue in tf.state_issues(state, task)))
            state["extensions"] = {}
            state["steps"] = [copy.deepcopy(state["steps"][0]) for _ in range(tf.MAX_STEPS + 1)]
            self.assertTrue(any("steps exceeds" in issue for issue in tf.state_issues(state, task)))
            for index in range(3):
                (task / "artifacts" / f"orphan-{index}.txt").write_text("x")
            with mock.patch.object(tf, "MAX_DOCTOR_ARTIFACT_ENTRIES", 2):
                report = tf.doctor(root.resolve(), 3600)
            self.assertIn("resource_budget", {item["code"] for item in report["findings"]})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(3): (root / f"task-{index}").mkdir()
            with mock.patch.object(tf, "MAX_TASK_DIRECTORIES", 2):
                report = tf.doctor(root.resolve(), 3600)
            self.assertEqual(report["findings"][0]["code"], "resource_or_io")

    def test_migration_guard_compares_exact_bytes_not_parsed_equivalence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = root / "legacy"; task.mkdir()
            state_path = task / "state.json"
            state_path.write_text('{"task_id":"legacy","status":"active"}\n', encoding="utf-8")
            class ReformattingLock:
                def __init__(self, _directory, **_kwargs): pass
                def __enter__(self):
                    value = json.loads(state_path.read_text())
                    state_path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
                    return self
                def __exit__(self, *_args): return None
            args = mock.Mock(task_id=["legacy"], apply=True)
            with mock.patch.object(tf, "TaskLock", ReformattingLock), self.assertRaisesRegex(tf.GoalFlowTaskError, "bytes changed"):
                tf.command_migrate(args, root.resolve(), "explicit")
            self.assertFalse(list(task.glob("state.json.bak-*")))

    def test_directory_identity_is_enforced_and_migration_repairs_with_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root, "actual")
            state = json.loads((task / "state.json").read_text()); state["task_id"] = "source-id"
            tf.atomic_json(task / "state.json", state)
            failed = self.run_cli(root, "heartbeat", "actual", expected=2)
            self.assertIn("must equal directory name", failed["stderr"])
            status = self.run_cli(root, "status", "actual")["tasks"][0]
            self.assertFalse(status["schema_valid"])
            applied = self.run_cli(root, "migrate", "actual", "--apply")
            self.assertEqual(applied["results"][0]["status"], "migrated")
            repaired = json.loads((task / "state.json").read_text())
            self.assertEqual(repaired["task_id"], "actual")
            self.assertEqual(repaired["extensions"]["migration_source"]["task_id"], "source-id")

    def test_legacy_goal_task_binding_requires_global_compatibility_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"; project.mkdir(); self.initialize_runtime(project)
            self.run_goalflow(project, "--compatibility-mode", "legacy-v1", "goal", "create-legacy", "--goal-id", "legacy", "--objective", "legacy", "--compatibility-confirm", "legacy-v1", "--expected-revision", "0")
            task_root = Path(directory) / "tasks"
            rejected = self.run_goalflow(project, "task", "--task-root", str(task_root), "init", "bound", "--title", "bound", "--goal-id", "legacy", expected=2)
            self.assertIn("legacy-v1 Goal read requires", rejected["stderr"])
            accepted = self.run_goalflow(project, "--compatibility-mode", "legacy-v1", "task", "--task-root", str(task_root), "init", "bound", "--title", "bound", "--goal-id", "legacy")
            self.assertEqual(accepted["status"], "initialized")
            default_status = self.run_goalflow(project, "task", "--task-root", str(task_root), "status", "bound")
            self.assertFalse(default_status["tasks"][0]["binding_valid"])
            compatible = self.run_goalflow(project, "--compatibility-mode", "legacy-v1", "task", "--task-root", str(task_root), "status", "bound")
            self.assertTrue(compatible["tasks"][0]["binding_valid"])

    def test_step_closure_transitions_and_timestamp_ordering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = self.initialize(root)
            rejected = self.run_cli(root, "step", "demo", "Inspect", "--status", "done", expected=2)
            self.assertIn("illegal step transition", rejected["stderr"])
            self.run_cli(root, "step", "demo", "Inspect", "--status", "running")
            rejected = self.run_cli(root, "step", "demo", "Inspect", "--status", "pending", expected=2)
            self.assertIn("illegal step transition", rejected["stderr"])
            self.run_cli(root, "step", "demo", "Inspect", "--status", "done")
            self.run_cli(root, "step", "demo", "Verify", "--status", "skipped")
            self.run_cli(root, "update", "demo", "--status", "done", "--summary", "closed")
            state = json.loads((task / "state.json").read_text())
            self.assertFalse(tf.state_issues(state, task))
            bad = copy.deepcopy(state); bad["updated_at"] = "2000-01-01T00:00:00Z"
            self.assertTrue(any("timestamps must satisfy" in issue or "exceeds task updated_at" in issue for issue in tf.state_issues(bad, task)))

    def test_frozen_taskflow_v2_fixture_reads_without_rewrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); task = root / "legacy-v2"; (task / "artifacts").mkdir(parents=True)
            source = REPO / "tests/fixtures/taskflow-v2/state.json"
            shutil.copyfile(source, task / "state.json")
            before = (task / "state.json").read_bytes()
            status = self.run_cli(root, "status", "legacy-v2")["tasks"][0]
            self.assertTrue(status["schema_valid"], status)
            migrated = self.run_cli(root, "migrate", "legacy-v2", "--apply")
            self.assertEqual(migrated["results"][0]["status"], "unchanged")
            self.assertEqual((task / "state.json").read_bytes(), before)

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
        self.assertIn("goalflow", schema["properties"])
        self.assertNotIn("goalflow", schema["required"])
        self.assertEqual(schema["properties"]["steps"]["maxItems"], tf.MAX_STEPS)
        self.assertEqual(schema["properties"]["artifacts"]["maxItems"], tf.MAX_ARTIFACTS)
        self.assertIn("codex-fallback-pi", schema["properties"]["workspace"]["properties"]["resolution"]["enum"])
        done_contract = schema["allOf"][2]["then"]["properties"]["steps"]["items"]["properties"]["status"]["enum"]
        self.assertEqual(set(done_contract), tf.DONE_STEP_STATUSES)
        package = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["name"], "goalflow")
        self.assertEqual(package["pi"]["extensions"], ["./extensions/goalflow.ts"])
        self.assertEqual(package["pi"]["skills"], ["./skills"])
        extension = (REPO / "extensions" / "goalflow.ts").read_text(encoding="utf-8")
        for api in ("truncateHead", "truncateTail", "DEFAULT_MAX_BYTES", "DEFAULT_MAX_LINES"):
            self.assertIn(api, extension)
        self.assertNotIn("timeout: 30_000", extension)
        for relative in (
            "templates/pi/AGENTS.md",
            "templates/pi/agents/executor.md",
            "templates/pi/agents/scout.md",
            "templates/pi/agents/remote-ops.md",
        ):
            self.assertTrue((REPO / relative).is_file())


if __name__ == "__main__":
    unittest.main()
