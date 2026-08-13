from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_load_routing import CLI, candidate, gf, request


class LoadRoutingSecurityTests(unittest.TestCase):
    def route(self, value: dict) -> dict:
        return gf.route_capacity_aware(value)

    def assert_rejected(self, value: dict) -> None:
        with self.assertRaises(gf.GoalFlowError):
            self.route(value)

    def run_cli(self, path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(CLI), "route", "--request", str(path)], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)

    def test_booleans_are_not_integers_in_every_integer_field(self):
        cases = (
            (lambda p: p.__setitem__("schema_version", True)),
            (lambda p: p["algorithm"].__setitem__("choice_count", True)),
            (lambda p: p["candidates"][0].__setitem__("weight", True)),
            (lambda p: p["candidates"][0].__setitem__("active", True)),
            (lambda p: p["candidates"][0].__setitem__("pending", True)),
            (lambda p: p["candidates"][0].__setitem__("max_concurrency", True)),
        )
        for mutate in cases:
            payload = request(candidates=[candidate("a", max_concurrency=2), candidate("b")])
            mutate(payload)
            self.assert_rejected(payload)

    def test_numeric_bounds_and_candidate_count_are_fail_closed(self):
        mutations = (
            lambda p: p["algorithm"].__setitem__("choice_count", 0),
            lambda p: p["algorithm"].__setitem__("choice_count", 25),
            lambda p: p["candidates"][0].__setitem__("weight", 0),
            lambda p: p["candidates"][0].__setitem__("active", -1),
            lambda p: p["candidates"][0].__setitem__("pending", -1),
            lambda p: p["candidates"][0].__setitem__("max_concurrency", 0),
        )
        for mutate in mutations:
            payload = request(candidates=[candidate("a"), candidate("b")])
            mutate(payload)
            self.assert_rejected(payload)
        self.assert_rejected(request(candidates=[]))
        self.assert_rejected(request(candidates=[candidate(f"w{i}") for i in range(25)]))

    def test_duplicate_ids_and_memberships_are_rejected(self):
        duplicate_ids = request(candidates=[candidate("same"), candidate("same")])
        self.assert_rejected(duplicate_ids)
        for field in ("profiles", "result_profiles"):
            payload = request()
            payload["candidates"][0][field].append(payload["candidates"][0][field][0])
            self.assert_rejected(payload)

    def test_timezone_equivalence_boundary_and_naive_time(self):
        payload = request(candidates=[candidate("ready", cooldown_until="2026-08-12T08:00:00+08:00")])
        self.assertEqual(self.route(payload)["selected_candidate_id"], "ready")
        payload["candidates"][0]["cooldown_until"] = "2026-08-12T00:00:01+00:00"
        self.assertEqual(self.route(payload)["status"], "blocked")
        payload["decision_time"] = "2026-08-12T00:00:00"
        self.assert_rejected(payload)
        payload = request(candidates=[candidate("a")])
        payload["candidates"][0]["cooldown_until"] = "2026-08-12T00:00:00"
        self.assert_rejected(payload)

    def test_cli_rejects_nonstandard_json_without_stdout(self):
        bad_documents = (b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}',
                         b'{"x":Infinity}', b'{"x":-Infinity}', b'\xff{}')
        with tempfile.TemporaryDirectory() as directory:
            for index, document in enumerate(bad_documents):
                path = Path(directory) / f"bad-{index}.json"
                path.write_bytes(document)
                process = self.run_cli(path)
                self.assertEqual(process.returncode, 2)
                self.assertEqual(process.stdout, "")

    def test_cli_enforces_exact_file_size_boundary(self):
        base = json.dumps(request(), separators=(",", ":")).encode("utf-8")
        exact = base + b" " * (gf.MAX_JSON_BYTES - len(base))
        self.assertEqual(len(exact), gf.MAX_JSON_BYTES)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_bytes(exact)
            self.assertEqual(self.run_cli(path).returncode, 0)
            path.write_bytes(exact + b" ")
            process = self.run_cli(path)
            self.assertEqual(process.returncode, 2)
            self.assertEqual(process.stdout, "")

    def test_cli_rejects_directory_and_leaf_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            directory_target = root / "directory"
            directory_target.mkdir()
            self.assertEqual(self.run_cli(directory_target).returncode, 2)
            real = root / "real.json"
            real.write_text(json.dumps(request()), encoding="utf-8")
            alias = root / "alias.json"
            alias.symlink_to(real)
            process = self.run_cli(alias)
            self.assertEqual(process.returncode, 2)
            self.assertEqual(process.stdout, "")

    def test_cli_rejects_parent_directory_symlink_alias(self):
        # This is intentionally red until read_route_request validates all parents.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_parent = root / "real"
            real_parent.mkdir()
            (real_parent / "request.json").write_text(json.dumps(request()), encoding="utf-8")
            alias_parent = root / "alias"
            alias_parent.symlink_to(real_parent, target_is_directory=True)
            process = self.run_cli(alias_parent / "request.json")
        self.assertEqual(process.returncode, 2)
        self.assertEqual(process.stdout, "")

    def test_maximum_route_result_shape_stays_bounded(self):
        payload = request("r" * 128, choice_count=24,
                          candidates=[candidate(("w" + str(i).zfill(3)) + "x" * 124) for i in range(24)])
        result = self.route(payload)
        self.assertEqual(result["eligible_candidate_count"], 24)
        self.assertEqual(len(result["considered_candidate_ids"]), 24)
        self.assertLessEqual(len(gf.canonical_bytes(result)), gf.MAX_ROUTE_RESULT_BYTES)

    def test_success_and_error_paths_do_not_mutate_input(self):
        valid = request(candidates=[candidate("a", active=2), candidate("b", pending=1)])
        valid_before = copy.deepcopy(valid)
        self.route(valid)
        self.assertEqual(valid, valid_before)
        invalid = request()
        invalid["candidates"][0]["weight"] = False
        invalid_before = copy.deepcopy(invalid)
        self.assert_rejected(invalid)
        self.assertEqual(invalid, invalid_before)


if __name__ == "__main__":
    unittest.main()
