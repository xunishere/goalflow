from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_load_routing import CLI, DECISION_TIME, candidate, gf, request, tie_break


class LoadRoutingConvergenceTests(unittest.TestCase):
    def route(self, payload: dict) -> dict:
        return gf.route_capacity_aware(payload)

    def assert_rejected(self, payload: dict) -> None:
        with self.assertRaises(gf.GoalFlowError):
            self.route(payload)

    def _oracle(self, payload: dict) -> tuple[list[str], list[str], str | None]:
        required = payload["required"]
        at = gf._route_timestamp(payload["decision_time"], "decision_time")
        eligible = [
            item for item in payload["candidates"]
            if item["enabled"] and item["healthy"] and not item["circuit_open"]
            and required["profile"] in item["profiles"]
            and required["result_profile"] in item["result_profiles"]
            and (item["max_concurrency"] is None or item["active"] + item["pending"] < item["max_concurrency"])
            and (item["cooldown_until"] is None or gf._route_timestamp(item["cooldown_until"], "cooldown") <= at)
        ]
        eligible.sort(key=lambda item: tie_break(payload["request_id"], item["id"]))
        considered = eligible if payload["algorithm"]["name"] == "least_loaded" else eligible[:min(payload["algorithm"]["choice_count"], len(eligible))]
        selected = None
        # Use only cross multiplication so the oracle has no floating-point dependency.
        for item in considered:
            if selected is None:
                selected = item
                continue
            left = (item["active"] + item["pending"] + 1) * selected["weight"]
            right = (selected["active"] + selected["pending"] + 1) * item["weight"]
            if left < right or (left == right and tie_break(payload["request_id"], item["id"]) < tie_break(payload["request_id"], selected["id"])):
                selected = item
        return [item["id"] for item in eligible], [item["id"] for item in considered], selected["id"] if selected else None

    def test_rfc3339_rejects_noncanonical_timestamp_spellings(self):
        for field, value in (
            ("decision_time", "2026-08-12 00:00:00+00:00"),
            ("decision_time", "20260812T000000+0000"),
            ("decision_time", "2026-08-12t00:00:00+00:00"),
            ("decision_time", "2026-08-12T00:00:00+00:00 "),
            ("cooldown_until", "2026-08-12 00:00:00Z"),
        ):
            with self.subTest(field=field, value=value):
                payload = request(candidates=[candidate("a")])
                if field == "decision_time":
                    payload[field] = value
                else:
                    payload["candidates"][0][field] = value
                self.assert_rejected(payload)
        for valid in ("2026-08-12T00:00:00Z", "2026-08-12T00:00:00.123456+08:00"):
            payload = request(candidates=[candidate("a")])
            payload["decision_time"] = valid
            self.assertEqual(self.route(payload)["selected_candidate_id"], "a")

    def test_huge_direct_integer_inputs_are_bounded(self):
        huge = 10 ** 100_000
        for field in ("active", "weight", "max_concurrency"):
            with self.subTest(field=field):
                item = candidate("a", max_concurrency=None)
                item[field] = huge
                if field == "max_concurrency":
                    item["active"] = 0
                with self.assertRaises(gf.GoalFlowError) as raised:
                    self.route(request(candidates=[item]))
                self.assertLessEqual(len(str(raised.exception).encode()), 4096)
        # Existing legitimate bignums must remain part of the exact arithmetic contract.
        self.assertEqual(self.route(request(candidates=[candidate("a", active=10 ** 100), candidate("b", active=10 ** 100 + 1)]))["selected_candidate_id"], "a")

    def test_huge_route_ids_have_bounded_errors_without_echoing_value(self):
        hostile = "x" * 1_000_000
        for mutate in (lambda p: p.__setitem__("request_id", hostile), lambda p: p["candidates"][0].__setitem__("id", hostile)):
            payload = request()
            mutate(payload)
            with self.assertRaises(gf.GoalFlowError) as raised:
                self.route(payload)
            message = str(raised.exception)
            self.assertLessEqual(len(message.encode()), 4096)
            self.assertNotIn(hostile, message)

    def test_relative_cli_request_is_accepted(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory)
            path = root / "request.json"
            path.write_text(json.dumps(request()), encoding="utf-8")
            relative = os.path.relpath(path, Path.cwd())
            process = subprocess.run([sys.executable, str(CLI), "route", "--request", relative], text=True, capture_output=True, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout)["status"], "proposed")

    def test_route_reader_rejects_dot_components_lexically(self):
        for raw in ("./request.json", "folder/../request.json", "../request.json"):
            with self.subTest(raw=raw):
                with self.assertRaises(gf.GoalFlowError):
                    gf._route_request_components(raw)

    def test_route_reader_rejects_nested_ancestor_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real = root / "real"
            (real / "nested").mkdir(parents=True)
            (real / "nested" / "request.json").write_text(json.dumps(request()), encoding="utf-8")
            (root / "alias").symlink_to(real, target_is_directory=True)
            with self.assertRaises(gf.GoalFlowError):
                gf.read_route_request(root / "alias" / "nested" / "request.json")

    def test_route_reader_fails_before_open_without_nofollow_or_dirfd(self):
        with mock.patch.object(gf.os, "O_NOFOLLOW", 0), mock.patch.object(gf.os, "supports_dir_fd", set()), mock.patch.object(gf.os, "open", side_effect=AssertionError("must not open")):
            with self.assertRaises(gf.GoalFlowError):
                gf.read_route_request("request.json")

    def test_route_reader_rejects_fifo_without_blocking(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo unavailable")
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / "request.fifo"
            os.mkfifo(fifo)
            with self.assertRaises(gf.GoalFlowError):
                gf.read_route_request(fifo)

    def test_leap_day_and_timestamp_suffix_validation(self):
        for timestamp in ("2024-02-29T23:59:59.000001-03:30", "2026-08-12T00:00:00Z", "2026-08-12T00:00:00.1+00:00"):
            payload = request(candidates=[candidate("a")])
            payload["decision_time"] = timestamp
            self.assertEqual(self.route(payload)["selected_candidate_id"], "a")

    def test_unknown_algorithm_and_required_values_fail_closed(self):
        payload = request(algorithm="least_loaded")
        payload["algorithm"]["name"] = "round_robin"
        self.assert_rejected(payload)
        for field, value in (("profile", "Unknown"), ("result_profile", "unknown")):
            payload = request()
            payload["required"][field] = value
            self.assert_rejected(payload)

    def test_common_factor_score_invariance(self):
        base = [candidate("a", active=3, pending=2, weight=5), candidate("b", active=5, pending=0, weight=7), candidate("c", active=0, pending=4, weight=3)]
        baseline = self.route(request("factor", candidates=base))
        scaled = copy.deepcopy(base)
        for item in scaled:
            item["active"] = (item["active"] + item["pending"] + 1) * 11 - 1
            item["pending"] = 0
            item["weight"] *= 11
        self.assertEqual(self.route(request("factor", candidates=scaled))["selected_candidate_id"], baseline["selected_candidate_id"])

    def test_active_pending_decomposition_is_score_invariant(self):
        first = request("decompose", candidates=[candidate("a", active=2, pending=5), candidate("b", active=4, pending=1)])
        second = copy.deepcopy(first)
        second["candidates"][0].update(active=6, pending=1)
        second["candidates"][1].update(active=0, pending=5)
        self.assertEqual(self.route(first)["selected_candidate_id"], self.route(second)["selected_candidate_id"])

    def test_dominated_candidate_cannot_displace_better_candidate(self):
        base = request("dominated", candidates=[candidate("best", active=2, pending=1, weight=4), candidate("other", active=9, weight=3)])
        before = self.route(base)["selected_candidate_id"]
        base["candidates"].append(candidate("dominated", active=30, pending=5, weight=1))
        self.assertEqual(self.route(base)["selected_candidate_id"], before)

    def test_exact_256_request_tie_map_oracle(self):
        ids = ["a", "b", "c", "d"]
        expected = {rid: min(ids, key=lambda cid: tie_break(rid, cid)) for rid in (f"tie-{index}" for index in range(256))}
        actual = {rid: self.route(request(rid, candidates=[candidate(cid) for cid in ids]))["selected_candidate_id"] for rid in expected}
        self.assertEqual(actual, expected)

    def test_power_of_two_prefix_oracle(self):
        workers = [candidate(name, active=index % 4, pending=(index * 3) % 5, weight=(index % 3) + 1) for index, name in enumerate("abcdefgh")]
        payload = request("p2-prefix", algorithm="power_of_two", choice_count=3, candidates=workers)
        eligible, considered, selected = self._oracle(payload)
        result = self.route(payload)
        self.assertEqual(result["considered_candidate_ids"], eligible[:3])
        self.assertEqual(result["considered_candidate_ids"], considered)
        self.assertEqual(result["selected_candidate_id"], selected)

    def test_ten_thousand_allocations_24_workers_have_bounded_gap(self):
        workers = [candidate(f"w{index:02d}") for index in range(24)]
        for turn in range(10_000):
            result = self.route(request(f"alloc-{turn}", candidates=workers))
            next(item for item in workers if item["id"] == result["selected_candidate_id"])["active"] += 1
        loads = [item["active"] for item in workers]
        self.assertLessEqual(max(loads) - min(loads), 8)

    def test_fixed_delayed_completions_are_deterministic(self):
        def trace() -> list[str]:
            workers = [candidate(f"w{i}") for i in range(5)]
            seen = []
            for turn in range(180):
                for index, worker in enumerate(workers):
                    if worker["active"] and (turn + index * 5) % 13 == 0:
                        worker["active"] -= 1
                result = self.route(request(f"delay-{turn}", candidates=workers))
                seen.append(result["selected_candidate_id"])
                next(item for item in workers if item["id"] == result["selected_candidate_id"])["active"] += 1
            return seen
        self.assertEqual(trace(), trace())

    def test_eligibility_truth_table_transitions(self):
        mutations = [
            ("enabled", False), ("healthy", False), ("circuit_open", True),
            ("profiles", ["Reviewer"]), ("result_profiles", ["decision"]),
            ("max_concurrency", 1), ("cooldown_until", "2026-08-12T00:00:01Z"),
        ]
        for field, value in mutations:
            with self.subTest(field=field):
                item = candidate("a", active=1 if field == "max_concurrency" else 0)
                item[field] = value
                self.assertEqual(self.route(request(candidates=[item]))["status"], "blocked")
        self.assertEqual(self.route(request(candidates=[candidate("a", cooldown_until="2026-08-12T00:00:00Z")]))["status"], "proposed")

    def test_historical_stickiness_for_identical_snapshot(self):
        payload = request("sticky", candidates=[candidate("a", active=3), candidate("b", active=3), candidate("c", active=3)])
        history = [self.route(copy.deepcopy(payload)) for _ in range(100)]
        self.assertEqual(history, [history[0]] * len(history))

    def test_equivalent_offsets_preserve_semantic_selection_and_fields(self):
        first = request("offset", candidates=[candidate("a", cooldown_until="2026-08-12T08:00:00+08:00"), candidate("b", active=2)])
        second = copy.deepcopy(first)
        second["decision_time"] = "2026-08-11T20:00:00-04:00"
        second["candidates"][0]["cooldown_until"] = "2026-08-12T00:00:00Z"
        left, right = self.route(first), self.route(second)
        for field in ("status", "reason", "eligible_candidate_count", "considered_candidate_ids", "selected_candidate_id", "algorithm"):
            self.assertEqual(left[field], right[field])

    def test_dynamic_permutation_checkpoints_match_oracle(self):
        workers = [candidate(f"w{i}", active=(i * 7) % 6, pending=(i * 11) % 3, weight=(i % 4) + 1) for i in range(12)]
        for turn in range(48):
            rotated = workers[turn % len(workers):] + workers[:turn % len(workers)]
            payload = request(f"checkpoint-{turn}", algorithm="power_of_two", choice_count=2 + turn % 4, candidates=copy.deepcopy(rotated))
            _, considered, selected = self._oracle(payload)
            result = self.route(payload)
            self.assertEqual(result["considered_candidate_ids"], considered)
            self.assertEqual(result["selected_candidate_id"], selected)
            next(item for item in workers if item["id"] == selected)["active"] += 1


if __name__ == "__main__":
    unittest.main()
