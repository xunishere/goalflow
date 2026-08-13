from __future__ import annotations

"""Fourth-round deterministic CLI and descriptor-lifecycle convergence checks.

Adapted patterns follow the primary CPython documentation for canonical JSON,
descriptor reads/opens, and bounded subprocess execution:
https://docs.python.org/3/library/json.html#json.dumps
https://docs.python.org/3/library/os.html#os.open
https://docs.python.org/3/library/os.html#os.read
https://docs.python.org/3/library/subprocess.html#subprocess.run
"""

import copy
import hashlib
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_load_routing import CLI, gf


def _payload(
    request_id: str = "round4-stable",
    *,
    decision_time: str = "2026-08-12T00:00:00Z",
) -> dict:
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_request",
        "request_id": request_id,
        "decision_time": decision_time,
        "algorithm": {"name": "power_of_two", "choice_count": 2},
        "required": {"profile": "Executor", "result_profile": "control"},
        "candidates": [
            {
                "id": "worker-alpha",
                "profiles": ["Executor"],
                "result_profiles": ["control"],
                "weight": 3,
                "active": 1,
                "pending": 0,
                "max_concurrency": 3,
                "enabled": True,
                "healthy": True,
                "circuit_open": False,
                "cooldown_until": None,
            }
        ],
    }


def _expected_decision(
    request_id: str = "round4-stable",
    *,
    decision_time: str = "2026-08-12T00:00:00Z",
) -> dict:
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_decision",
        "request_id": request_id,
        "decision_time": decision_time,
        "algorithm": {"name": "power_of_two", "choice_count": 2},
        "status": "proposed",
        "reason": None,
        "eligible_candidate_count": 1,
        "considered_candidate_ids": ["worker-alpha"],
        "selected_candidate_id": "worker-alpha",
    }


def _canonical(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")


class LoadRoutingConvergenceRound4Tests(unittest.TestCase):
    subprocess_calls = 0
    direct_reads = 0

    def run_cli(
        self,
        raw_path: str,
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        project_root: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        command = [sys.executable, str(CLI)]
        if project_root is not None:
            command.extend(("--project-root", str(project_root)))
        command.extend(("route", "--request", raw_path))
        child_env = dict(os.environ) if env is None else dict(env)
        child_env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.__class__.subprocess_calls += 1
        return subprocess.run(
            command,
            cwd=cwd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=3.0,
        )

    def read_direct(self, path: Path) -> dict:
        self.__class__.direct_reads += 1
        return gf.read_route_request(path)

    def snapshot(self, root: Path) -> tuple[tuple[str, int, int, int, str | None], ...]:
        records: list[tuple[str, int, int, int, str | None]] = []

        def visit(directory: Path) -> None:
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
            for entry in ordered:
                path = Path(entry.path)
                observed = entry.stat(follow_symlinks=False)
                digest = hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(observed.st_mode) else None
                records.append(
                    (
                        path.relative_to(root).as_posix(),
                        observed.st_mode,
                        observed.st_size,
                        observed.st_mtime_ns,
                        digest,
                    )
                )
                if stat.S_ISDIR(observed.st_mode):
                    visit(path)

        visit(root)
        return tuple(records)

    def assert_success(self, process: subprocess.CompletedProcess[bytes], expected: bytes) -> None:
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, b"")
        self.assertEqual(process.stdout, expected)

    def test_cli_bytes_ignore_hash_seed_timezone_hostile_roots_and_missing_project_root(self):
        expected = _canonical(_expected_decision())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / "request.json"
            request_path.write_bytes(_canonical(_payload()))
            hostile_task_root = root / "task-root-is-a-file"
            hostile_home = root / "home-is-a-file"
            hostile_task_root.write_text("not a directory", encoding="utf-8")
            hostile_home.write_text("not a directory", encoding="utf-8")
            missing_project = root / "project-does-not-exist"
            before = self.snapshot(root)
            observed: list[bytes] = []
            for seed, timezone in itertools.product(
                ("0", "1", "8675309"),
                ("UTC0", "Pacific/Kiritimati", "Etc/GMT+12"),
            ):
                env = dict(os.environ)
                env.update(
                    {
                        "PYTHONHASHSEED": seed,
                        "TZ": timezone,
                        "GOALFLOW_TASK_ROOT": str(hostile_task_root),
                        "GOALFLOW_HOME": str(hostile_home),
                    }
                )
                process = self.run_cli(
                    str(request_path), cwd=root, env=env, project_root=missing_project
                )
                self.assert_success(process, expected)
                observed.append(process.stdout)
                self.assertEqual(self.snapshot(root), before)
            self.assertEqual(observed, [expected] * 9)
            self.assertFalse(missing_project.exists())
            self.assertFalse((root / ".codex-runtime").exists())
            self.assertFalse((root / ".pi-tasks").exists())

    def test_json_whitespace_and_top_and_nested_key_orders_canonicalize_identically(self):
        payload = _payload("order-and-whitespace")
        expected = _canonical(_expected_decision("order-and-whitespace"))
        reversed_payload = {
            key: payload[key]
            for key in reversed(tuple(payload))
        }
        reversed_payload["algorithm"] = {
            key: payload["algorithm"][key] for key in reversed(tuple(payload["algorithm"]))
        }
        reversed_payload["required"] = {
            key: payload["required"][key] for key in reversed(tuple(payload["required"]))
        }
        reversed_payload["candidates"] = [
            {key: payload["candidates"][0][key] for key in reversed(tuple(payload["candidates"][0]))}
        ]
        documents = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            json.dumps(payload, ensure_ascii=False, indent=4, sort_keys=True).encode("utf-8") + b"\n",
            (" \n\t" + json.dumps(reversed_payload, ensure_ascii=False, separators=(", ", ": ")) + "\r\n").encode("utf-8"),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outputs = []
            for index, document in enumerate(documents):
                path = root / f"variant-{index}.json"
                path.write_bytes(document)
                process = self.run_cli(path.name, cwd=root)
                self.assert_success(process, expected)
                outputs.append(process.stdout)
        self.assertEqual(outputs, [expected] * len(documents))

    def test_absolute_simple_relative_unicode_and_regular_hard_link_paths_match(self):
        expected = _canonical(_expected_decision("path-equivalence"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = root / "inputs"
            inputs.mkdir()
            unicode_path = inputs / "路由 请求.json"
            unicode_path.write_bytes(_canonical(_payload("path-equivalence")))
            hard_link = inputs / "request-hard-link.json"
            os.link(unicode_path, hard_link)
            self.assertTrue(stat.S_ISREG(os.lstat(hard_link).st_mode))
            self.assertEqual(os.stat(unicode_path).st_ino, os.stat(hard_link).st_ino)
            spellings = (str(unicode_path), "inputs/路由 请求.json", "inputs/request-hard-link.json")
            outputs = []
            for spelling in spellings:
                process = self.run_cli(spelling, cwd=root)
                self.assert_success(process, expected)
                outputs.append(process.stdout)
        self.assertEqual(outputs, [expected] * len(spellings))

    def test_read_only_regular_request_in_read_only_directory_succeeds_without_writes(self):
        expected = _canonical(_expected_decision("read-only-input"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            locked = root / "locked-input"
            locked.mkdir()
            path = locked / "request.json"
            path.write_bytes(_canonical(_payload("read-only-input")))
            os.chmod(path, 0o444)
            os.chmod(locked, 0o555)
            try:
                before = self.snapshot(root)
                process = self.run_cli(str(path), cwd=root)
                self.assert_success(process, expected)
                self.assertEqual(self.snapshot(root), before)
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o444)
                self.assertEqual(stat.S_IMODE(os.stat(locked).st_mode), 0o555)
            finally:
                os.chmod(locked, 0o755)
                os.chmod(path, 0o644)

    def test_success_output_is_one_utf8_sorted_roundtrippable_bounded_json_line(self):
        expected_object = _expected_decision("one-canonical-line")
        expected = _canonical(expected_object)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "request.json"
            path.write_bytes(_canonical(_payload("one-canonical-line")))
            process = self.run_cli(path.name, cwd=root)
        self.assert_success(process, expected)
        decoded = process.stdout.decode("utf-8", errors="strict")
        self.assertTrue(process.stdout.endswith(b"\n"))
        self.assertEqual(process.stdout.count(b"\n"), 1)
        self.assertNotIn(b"\r", process.stdout)
        self.assertLessEqual(len(process.stdout), 4096)
        round_tripped = json.loads(decoded)
        self.assertEqual(round_tripped, expected_object)
        self.assertEqual(list(round_tripped), sorted(round_tripped))
        self.assertEqual(_canonical(round_tripped), process.stdout)

    def test_growing_same_regular_file_from_os_read_hook_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "grow.json"
            path.write_bytes(_canonical(_payload("grow-during-read")))
            real_read = os.read
            mutated = False

            def growing_read(descriptor: int, count: int) -> bytes:
                nonlocal mutated
                chunk = real_read(descriptor, count)
                if chunk and not mutated:
                    mutated = True
                    with path.open("ab") as handle:
                        handle.write(b" ")
                return chunk

            with mock.patch.object(gf.os, "read", side_effect=growing_read):
                with self.assertRaises(gf.GoalFlowError) as raised:
                    self.read_direct(path)
            self.assertTrue(mutated)
            self.assertEqual(str(raised.exception), "route request changed while being read")

    def test_truncating_same_regular_file_from_os_read_hook_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "truncate.json"
            original = _canonical(_payload("truncate-during-read"))
            path.write_bytes(original)
            real_read = os.read
            mutated = False

            def truncating_read(descriptor: int, count: int) -> bytes:
                nonlocal mutated
                chunk = real_read(descriptor, count)
                if chunk and not mutated:
                    mutated = True
                    with path.open("r+b") as handle:
                        handle.truncate(len(original) // 2)
                return chunk

            with mock.patch.object(gf.os, "read", side_effect=truncating_read):
                with self.assertRaises(gf.GoalFlowError) as raised:
                    self.read_direct(path)
            self.assertTrue(mutated)
            self.assertEqual(str(raised.exception), "route request changed while being read")

    def test_repeated_successful_direct_reads_close_every_opened_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "descriptor-success.json"
            expected = _payload("descriptor-success")
            path.write_bytes(_canonical(expected))
            real_open = os.open
            for iteration in range(10):
                opened: list[int] = []

                def recording_open(
                    raw: object,
                    flags: int,
                    mode: int = 0o777,
                    *,
                    dir_fd: int | None = None,
                ) -> int:
                    descriptor = real_open(raw, flags, mode, dir_fd=dir_fd)
                    opened.append(descriptor)
                    return descriptor

                with self.subTest(iteration=iteration), mock.patch.object(
                    gf.os, "open", side_effect=recording_open
                ) as patched_open:
                    with mock.patch.object(gf.os, "supports_dir_fd", {patched_open}):
                        self.assertEqual(self.read_direct(path), expected)
                self.assertGreaterEqual(len(opened), 2)
                self.assertEqual(len(opened), len(set(opened)))
                for descriptor in opened:
                    with self.assertRaises(OSError):
                        os.fstat(descriptor)

    def test_valid_offset_extremes_and_zero_through_six_fraction_digits_echo_exactly(self):
        timestamps = (
            "2026-08-12T00:00:00-23:59",
            "2026-08-12T00:00:00+23:59",
            "2026-08-12T00:00:00Z",
            *(f"2026-08-12T00:00:00.{''.join(str(index) for index in range(1, digits + 1))}Z" for digits in range(1, 7)),
        )
        self.assertEqual(len(timestamps), 9)
        for timestamp in timestamps:
            with self.subTest(timestamp=timestamp):
                payload = _payload("timestamp-echo", decision_time=timestamp)
                before = copy.deepcopy(payload)
                self.assertEqual(
                    gf.route_capacity_aware(payload),
                    _expected_decision("timestamp-echo", decision_time=timestamp),
                )
                self.assertEqual(payload, before)

    def test_repeated_subprocess_replay_is_stateless_and_preserves_complete_tree_snapshot(self):
        expected = _canonical(_expected_decision("stateless-replay"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = root / "input-tree" / "nested"
            inputs.mkdir(parents=True)
            request_path = inputs / "request.json"
            request_path.write_bytes(_canonical(_payload("stateless-replay")))
            (root / "input-tree" / "sentinel-雪.txt").write_bytes(b"immutable sentinel\n")
            (root / "input-tree" / "empty").mkdir()
            before = self.snapshot(root)
            outputs = []
            for _ in range(10):
                process = self.run_cli("input-tree/nested/request.json", cwd=root)
                self.assert_success(process, expected)
                outputs.append(process.stdout)
                self.assertEqual(self.snapshot(root), before)
            self.assertEqual(outputs, [expected] * 10)


if __name__ == "__main__":
    unittest.main()
