from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_load_routing import CLI, candidate, gf, request


class LoadRoutingCliAdversarialTests(unittest.TestCase):
    """CLI boundary cases that must fail closed without creating runtime state."""

    def run_cli(self, raw_path: str, *, cwd: Path | None = None, timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "route", "--request", raw_path],
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )

    def assert_cli_rejected(self, raw_path: str, *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        process = self.run_cli(raw_path, cwd=cwd)
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertLessEqual(len(process.stderr.encode("utf-8")), 1024)
        return process

    def test_parser_rejects_non_object_bom_and_concatenated_documents(self):
        documents = (b"", b"null", b"[]", b'{}{}', b'{} trailing', b"\xef\xbb\xbf{}")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, document in enumerate(documents):
                with self.subTest(index=index):
                    path = root / f"parser-{index}.json"
                    path.write_bytes(document)
                    self.assert_cli_rejected(str(path))

    def test_route_has_no_runtime_or_incidental_write_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "request.json"
            path.write_text(json.dumps(request(), separators=(",", ":")), encoding="utf-8")
            before = sorted(item.relative_to(root).as_posix() for item in root.rglob("*"))
            process = self.run_cli(str(path), cwd=root)
            after = sorted(item.relative_to(root).as_posix() for item in root.rglob("*"))
            self.assertFalse((root / ".codex-runtime").exists())
            self.assertFalse((root / ".pi-tasks").exists())
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(before, ["request.json"])
        self.assertEqual(after, before)

    def test_cli_rejects_lexical_traversal_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            path = root / "request.json"
            path.write_text(json.dumps(request()), encoding="utf-8")
            process = self.assert_cli_rejected(f"{root}/nested/../request.json")
            self.assertEqual(sorted(item.name for item in root.iterdir()), ["nested", "request.json"])
        self.assertIn("path is invalid", process.stderr)

    def test_unusual_but_valid_request_path_and_payload_are_supported(self):
        payload = request("request._-9", candidates=[candidate(
            "worker._-9",
            profiles=["Executor", "Reviewer"],
            result_profiles=["control", "decision", "evidence"],
            weight=7,
            active=1,
            pending=1,
            max_concurrency=3,
            cooldown_until="2026-08-11T16:00:00.123456-08:00",
        )])
        payload["decision_time"] = "2026-08-12T00:00:00.123456Z"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "路由 request.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            process = self.run_cli(str(path))
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(result["selected_candidate_id"], "worker._-9")
        self.assertLessEqual(len(process.stdout.encode("utf-8")), gf.MAX_ROUTE_RESULT_BYTES)

    def test_hostile_schema_value_has_bounded_cli_error_without_reflection(self):
        hostile = "x" * 32_768
        payload = request()
        payload["request_id"] = hostile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hostile.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            process = self.assert_cli_rejected(str(path))
        self.assertNotIn(hostile, process.stderr)
        self.assertIn("route request_id is invalid", process.stderr)

    def test_fifo_request_returns_within_timeout_without_writer(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo unavailable")
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / "request.fifo"
            os.mkfifo(fifo)
            process = self.assert_cli_rejected(str(fifo))
        self.assertIn("not regular", process.stderr)


if __name__ == "__main__":
    unittest.main()
