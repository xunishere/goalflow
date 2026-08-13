from __future__ import annotations

"""Fresh fail-closed boundaries for the capacity-aware route request surface."""

import copy
import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_load_routing import CLI, candidate, gf, request


class LoadRoutingConvergenceRound2Tests(unittest.TestCase):
    STDERR_LIMIT = 1024

    def run_cli(self, raw_path: str, *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "route", "--request", raw_path],
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=3.0,
        )

    def snapshot(self, root: Path) -> tuple[tuple[str, str, int, str | None], ...]:
        records: list[tuple[str, str, int, str | None]] = []

        def visit(directory: Path) -> None:
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
            for entry in ordered:
                path = Path(entry.path)
                observed = entry.stat(follow_symlinks=False)
                relative = path.relative_to(root).as_posix()
                if stat.S_ISREG(observed.st_mode):
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    kind = "file"
                elif stat.S_ISDIR(observed.st_mode):
                    digest = None
                    kind = "directory"
                elif stat.S_ISSOCK(observed.st_mode):
                    digest = None
                    kind = "socket"
                else:
                    digest = None
                    kind = "other"
                records.append((relative, kind, stat.S_IMODE(observed.st_mode), digest))
                if kind == "directory":
                    visit(path)

        visit(root)
        return tuple(records)

    def assert_cli_rejected(
        self,
        raw_path: str,
        *,
        root: Path,
        single_physical_line: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        before = self.snapshot(root)
        process = self.run_cli(raw_path, cwd=root)
        after = self.snapshot(root)
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertLessEqual(len(process.stderr.encode("utf-8")), self.STDERR_LIMIT)
        self.assertEqual(after, before, "a rejected route request mutated its temporary tree")
        if single_physical_line:
            self.assertTrue(process.stderr.endswith("\n"), process.stderr)
            self.assertEqual(process.stderr.count("\n"), 1, process.stderr)
            self.assertFalse(
                any(ord(character) < 32 for character in process.stderr[:-1]),
                repr(process.stderr),
            )
        return process

    def test_nested_duplicate_json_keys_are_rejected_without_writes(self):
        raw = (
            b'{"schema_version":1,"record_type":"goalflow_route_request",'
            b'"request_id":"nested-duplicate","decision_time":"2026-08-12T00:00:00Z",'
            b'"algorithm":{"name":"least_loaded","name":"power_of_two","choice_count":2},'
            b'"required":{"profile":"Executor","result_profile":"control"},"candidates":[]}'
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "nested-duplicate.json"
            path.write_bytes(raw)
            process = self.assert_cli_rejected(path.name, root=root)
        self.assertIn("duplicate JSON key", process.stderr)

    def test_hostile_nested_duplicate_key_cannot_inject_diagnostic_lines(self):
        hostile_key = "nested\nforged: second diagnostic\r\t\x1b"
        encoded_key = json.dumps(hostile_key, ensure_ascii=False)
        raw = ("{\"outer\":{" + encoded_key + ":1," + encoded_key + ":2}}").encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "hostile-duplicate.json"
            path.write_bytes(raw)
            process = self.assert_cli_rejected(
                path.name, root=root, single_physical_line=True
            )
        self.assertIn("duplicate JSON key", process.stderr)

    def test_json_non_ascii_numeric_digits_are_not_numbers(self):
        documents = (
            b'{"schema_version":\xd9\xa1}',  # ARABIC-INDIC DIGIT ONE
            b'{"schema_version":\xef\xbc\x91}',  # FULLWIDTH DIGIT ONE
            b'{"schema_version":-\xd9\xa1}',
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, document in enumerate(documents):
                with self.subTest(index=index):
                    path = root / f"non-ascii-digit-{index}.json"
                    path.write_bytes(document)
                    self.assert_cli_rejected(path.name, root=root)

    def test_json_invalid_escape_families_are_rejected_without_writes(self):
        documents = (
            b'{"x":"\\x00"}',
            b'{"x":"\\q"}',
            b'{"x":"\\u123"}',
            b'{"x":"line\\\ncontinuation"}',
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, document in enumerate(documents):
                with self.subTest(index=index):
                    path = root / f"invalid-escape-{index}.json"
                    path.write_bytes(document)
                    self.assert_cli_rejected(path.name, root=root)

    def test_json_integer_digit_limit_fails_closed_and_bounded(self):
        document = b'{"schema_version":' + (b"9" * 100_000) + b"}"
        self.assertLess(len(document), gf.MAX_JSON_BYTES)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "too-many-digits.json"
            path.write_bytes(document)
            self.assert_cli_rejected(path.name, root=root)

    def test_json_deep_nesting_fails_closed_and_bounded(self):
        depth = 4_000
        document = b'{"nested":' + (b"[" * depth) + b"0" + (b"]" * depth) + b"}"
        self.assertLess(len(document), gf.MAX_JSON_BYTES)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "deep.json"
            path.write_bytes(document)
            self.assert_cli_rejected(path.name, root=root)

    def test_direct_api_wrong_scalar_and_container_types_are_bounded_and_pure(self):
        mutations = (
            lambda value: value.__setitem__("schema_version", "1"),
            lambda value: value.__setitem__("record_type", ["goalflow_route_request"]),
            lambda value: value.__setitem__("request_id", {"id": "x"}),
            lambda value: value.__setitem__("decision_time", 0),
            lambda value: value.__setitem__("algorithm", ["least_loaded", 2]),
            lambda value: value["algorithm"].__setitem__("choice_count", 2.0),
            lambda value: value.__setitem__("required", "Executor"),
            lambda value: value["required"].__setitem__("profile", ["Executor"]),
            lambda value: value["required"].__setitem__("result_profile", {"control"}),
            lambda value: value.__setitem__("candidates", {"candidate": "a"}),
            lambda value: value["candidates"].__setitem__(0, "candidate"),
            lambda value: value["candidates"][0].__setitem__("id", ["a"]),
            lambda value: value["candidates"][0].__setitem__("profiles", "Executor"),
            lambda value: value["candidates"][0].__setitem__("result_profiles", {"control": True}),
            lambda value: value["candidates"][0].__setitem__("weight", "1"),
            lambda value: value["candidates"][0].__setitem__("active", []),
            lambda value: value["candidates"][0].__setitem__("pending", 0.0),
            lambda value: value["candidates"][0].__setitem__("max_concurrency", {}),
            lambda value: value["candidates"][0].__setitem__("enabled", 1),
            lambda value: value["candidates"][0].__setitem__("healthy", "yes"),
            lambda value: value["candidates"][0].__setitem__("circuit_open", None),
            lambda value: value["candidates"][0].__setitem__("cooldown_until", []),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                payload = request(candidates=[candidate("a", max_concurrency=2)])
                mutate(payload)
                before = copy.deepcopy(payload)
                with self.assertRaises(gf.GoalFlowError) as raised:
                    gf.route_capacity_aware(payload)
                self.assertLessEqual(len(str(raised.exception).encode("utf-8")), self.STDERR_LIMIT)
                self.assertEqual(payload, before)

    def test_parent_rename_and_replacement_stays_descriptor_anchored_or_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root / "parent"
            parent.mkdir()
            path = parent / "request.json"
            path.write_text(json.dumps(request("original-parent")), encoding="utf-8")
            moved = root / "opened-parent"
            replacement_payload = request("replacement-parent")
            real_open = os.open
            state: dict[str, object] = {"triggered": False, "snapshot": None}

            def racing_open(raw: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
                descriptor = real_open(raw, flags, mode, dir_fd=dir_fd)
                if raw == "parent" and flags & os.O_DIRECTORY and not state["triggered"]:
                    state["triggered"] = True
                    parent.rename(moved)
                    parent.mkdir()
                    (parent / "request.json").write_text(json.dumps(replacement_payload), encoding="utf-8")
                    state["snapshot"] = self.snapshot(root)
                return descriptor

            with mock.patch.object(gf.os, "open", side_effect=racing_open) as patched_open:
                with mock.patch.object(gf.os, "supports_dir_fd", {patched_open}):
                    try:
                        result = gf.read_route_request(path)
                    except gf.GoalFlowError as exc:
                        result = None
                        self.assertLessEqual(len(str(exc).encode("utf-8")), self.STDERR_LIMIT)

            self.assertTrue(state["triggered"])
            self.assertEqual(self.snapshot(root), state["snapshot"])
            if result is not None:
                self.assertEqual(result["request_id"], "original-parent")
                self.assertNotEqual(result["request_id"], replacement_payload["request_id"])

    def test_leaf_rename_and_replacement_reads_same_handle_or_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "request.json"
            path.write_text(json.dumps(request("original-leaf")), encoding="utf-8")
            moved = root / "opened-request.json"
            replacement_payload = request("replacement-leaf")
            real_open = os.open
            state: dict[str, object] = {"triggered": False, "snapshot": None}

            def racing_open(raw: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
                descriptor = real_open(raw, flags, mode, dir_fd=dir_fd)
                if raw == "request.json" and not flags & os.O_DIRECTORY and not state["triggered"]:
                    state["triggered"] = True
                    path.rename(moved)
                    path.write_text(json.dumps(replacement_payload), encoding="utf-8")
                    state["snapshot"] = self.snapshot(root)
                return descriptor

            with mock.patch.object(gf.os, "open", side_effect=racing_open) as patched_open:
                with mock.patch.object(gf.os, "supports_dir_fd", {patched_open}):
                    try:
                        result = gf.read_route_request(path)
                    except gf.GoalFlowError as exc:
                        result = None
                        self.assertLessEqual(len(str(exc).encode("utf-8")), self.STDERR_LIMIT)

            self.assertTrue(state["triggered"])
            self.assertEqual(self.snapshot(root), state["snapshot"])
            if result is not None:
                self.assertEqual(result["request_id"], "original-leaf")
                self.assertNotEqual(result["request_id"], replacement_payload["request_id"])

    def test_unix_socket_repeat_rejections_close_every_opened_descriptor(self):
        if not hasattr(socket, "AF_UNIX"):
            self.skipTest("Unix domain sockets unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "request.sock"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(path))
                expected_tree = self.snapshot(root)
                real_open = os.open
                for iteration in range(12):
                    opened: list[int] = []

                    def recording_open(raw: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
                        descriptor = real_open(raw, flags, mode, dir_fd=dir_fd)
                        opened.append(descriptor)
                        return descriptor

                    with self.subTest(iteration=iteration), mock.patch.object(
                        gf.os, "open", side_effect=recording_open
                    ) as patched_open:
                        with mock.patch.object(gf.os, "supports_dir_fd", {patched_open}):
                            with self.assertRaises(gf.GoalFlowError) as raised:
                                gf.read_route_request(path)
                    self.assertLessEqual(len(str(raised.exception).encode("utf-8")), self.STDERR_LIMIT)
                    self.assertTrue(opened)
                    for descriptor in set(opened):
                        with self.assertRaises(OSError):
                            os.fstat(descriptor)
                    self.assertEqual(self.snapshot(root), expected_tree)
            finally:
                server.close()

    def test_rfc3339_unknown_local_offset_is_utc_equivalent_but_echoed_exactly(self):
        negative_zero = request(
            "negative-zero",
            candidates=[candidate("ready", cooldown_until="2026-08-12T00:00:00Z")],
        )
        negative_zero["decision_time"] = "2026-08-12T00:00:00-00:00"
        utc = copy.deepcopy(negative_zero)
        utc["decision_time"] = "2026-08-12T00:00:00Z"
        left = gf.route_capacity_aware(negative_zero)
        right = gf.route_capacity_aware(utc)
        self.assertEqual(left["decision_time"], "2026-08-12T00:00:00-00:00")
        self.assertEqual(right["decision_time"], "2026-08-12T00:00:00Z")
        for field in left.keys() - {"decision_time"}:
            self.assertEqual(left[field], right[field], field)

    def test_distinct_submicrosecond_instants_never_create_false_eligibility(self):
        payload = request(
            "submicrosecond",
            candidates=[candidate("later", cooldown_until="2026-08-12T00:00:00.1234562Z")],
        )
        payload["decision_time"] = "2026-08-12T00:00:00.1234561Z"
        before = copy.deepcopy(payload)
        try:
            result = gf.route_capacity_aware(payload)
        except gf.GoalFlowError as exc:
            self.assertLessEqual(len(str(exc).encode("utf-8")), self.STDERR_LIMIT)
        else:
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["eligible_candidate_count"], 0)
            self.assertIsNone(result["selected_candidate_id"])
        self.assertEqual(payload, before)

    def test_hostile_control_characters_in_missing_path_cannot_inject_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hostile = "missing\nforged: success\r\t\x1b.json"
            process = self.assert_cli_rejected(
                hostile, root=root, single_physical_line=True
            )
        self.assertIn("goalflow:", process.stderr)


if __name__ == "__main__":
    unittest.main()
