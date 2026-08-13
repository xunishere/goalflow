from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PLUGIN = Path(__file__).resolve().parents[1]
CLI = PLUGIN / "scripts" / "goalflow.py"
FIXTURE = Path(__file__).parent / "fixtures" / "load-routing" / "cases.json"
SPEC = importlib.util.spec_from_file_location("goalflow_capacity_router", CLI)
assert SPEC and SPEC.loader
gf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gf)

DECISION_TIME = "2026-08-12T00:00:00+00:00"
PROFILE = "Executor"


def candidate(candidate_id: str, **overrides: object) -> dict:
    item = {
        "id": candidate_id,
        "profiles": [PROFILE],
        "result_profiles": ["control", "decision", "evidence"],
        "weight": 1,
        "active": 0,
        "pending": 0,
        "max_concurrency": None,
        "enabled": True,
        "healthy": True,
        "circuit_open": False,
        "cooldown_until": None,
    }
    item.update(overrides)
    return item


def request(request_id: str = "request-1", *, algorithm: str = "least_loaded", choice_count: int = 2,
            candidates: list[dict] | None = None) -> dict:
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_request",
        "request_id": request_id,
        "decision_time": DECISION_TIME,
        "algorithm": {"name": algorithm, "choice_count": choice_count},
        "required": {"profile": PROFILE, "result_profile": "control"},
        "candidates": candidates if candidates is not None else [candidate("a"), candidate("b")],
    }


def tie_break(request_id: str, candidate_id: str) -> tuple[str, str]:
    return (hashlib.sha256(f"{request_id}:{candidate_id}".encode("utf-8")).hexdigest(), candidate_id)


class CapacityAwareRoutingTests(unittest.TestCase):
    def route(self, payload: dict) -> dict:
        return gf.route_capacity_aware(payload)

    def assert_selected(self, payload: dict, selected: str) -> dict:
        result = self.route(payload)
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(result["selected_candidate_id"], selected)
        self.assertEqual(result["request_id"], payload["request_id"])
        self.assertLessEqual(len(json.dumps(result, sort_keys=True, separators=(",", ":"))), 4096)
        return result

    def test_cli_and_api_are_parity_and_route_needs_no_runtime(self):
        payload = request(candidates=[candidate("low", active=0), candidate("high", active=4)])
        expected = self.route(copy.deepcopy(payload))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            process = subprocess.run([sys.executable, str(CLI), "route", "--request", str(path)], text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout), expected)

    def test_fixture_weighted_predicted_load_and_pending_are_counted(self):
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
        for name in ("weighted", "pending"):
            with self.subTest(case=name):
                case = cases[name]
                payload = request(case["request_id"], candidates=[candidate(item.pop("id"), **item) for item in copy.deepcopy(case["candidates"])])
                payload["algorithm"] = case["algorithm"]
                self.assert_selected(payload, case["selected_candidate_id"])

    def test_excludes_unavailable_incompatible_and_cooling_candidates(self):
        payload = request(candidates=[
            candidate("disabled", enabled=False), candidate("unhealthy", healthy=False),
            candidate("circuit", circuit_open=True), candidate("saturated", max_concurrency=1, active=1),
            candidate("cooling", cooldown_until="2026-08-12T00:01:00+00:00"),
            candidate("wrong-profile", profiles=["Reviewer"]),
            candidate("wrong-result", result_profiles=["decision"]), candidate("eligible", active=5),
        ])
        self.assert_selected(payload, "eligible")

    def test_all_ineligible_blocks_without_mutating_input(self):
        payload = request(candidates=[candidate("off", enabled=False), candidate("full", max_concurrency=1, active=1)])
        original = copy.deepcopy(payload)
        result = self.route(payload)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "NO_ELIGIBLE_CAPACITY")
        self.assertIsNone(result["selected_candidate_id"])
        self.assertEqual(payload, original)

    def test_ties_are_stable_and_permutation_invariant(self):
        payload = request("tie-request", candidates=[candidate("alpha"), candidate("beta"), candidate("gamma")])
        first = self.route(payload)
        second = self.route(copy.deepcopy(payload))
        reversed_result = self.route(request("tie-request", candidates=list(reversed(payload["candidates"]))))
        self.assertEqual(first, second)
        self.assertEqual(first["selected_candidate_id"], reversed_result["selected_candidate_id"])

    def test_power_of_two_deterministically_considers_choices_and_selects_its_minimum(self):
        payload = request("p2-request", algorithm="power_of_two", choice_count=2, candidates=[
            candidate("a", active=8), candidate("b", active=3), candidate("c", active=1), candidate("d", active=0),
        ])
        first = self.route(payload)
        second = self.route(copy.deepcopy(payload))
        self.assertEqual(first, second)
        considered = first["considered_candidate_ids"]
        self.assertEqual(len(considered), 2)
        self.assertEqual(len(set(considered)), 2)
        eligible = {item["id"]: item for item in payload["candidates"]}
        scores = {name: (eligible[name]["active"] + eligible[name]["pending"] + 1) / eligible[name]["weight"] for name in considered}
        self.assertEqual(first["selected_candidate_id"], min(scores, key=lambda name: (scores[name], tie_break(payload["request_id"], name))))

    def test_recovery_rejoins_on_a_fresh_snapshot(self):
        case = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]["rejoin"]
        unavailable = request(case["request_id"], candidates=[candidate("recovered", healthy=False), candidate("loaded", active=4)])
        self.assert_selected(unavailable, "loaded")
        fresh = request(case["request_id"], candidates=[candidate(item.pop("id"), **item) for item in copy.deepcopy(case["candidates"])])
        self.assert_selected(fresh, case["selected_candidate_id"])

    def test_malformed_and_unknown_fields_fail_closed(self):
        malformed = request()
        malformed["decision_time"] = "not-a-time"
        with self.assertRaises(Exception):
            self.route(malformed)
        unknown = request()
        unknown["surprise"] = True
        with self.assertRaises(Exception):
            self.route(unknown)
        candidate_unknown = request()
        candidate_unknown["candidates"][0]["surprise"] = True
        with self.assertRaises(Exception):
            self.route(candidate_unknown)

    def test_fixed_seed_churn_is_deterministic_and_keeps_gap_bounded(self):
        workers = [candidate("worker-a"), candidate("worker-b"), candidate("worker-c"), candidate("worker-d")]
        trace: list[str] = []
        snapshots: list[dict] = []
        for turn in range(96):
            for index, worker in enumerate(workers):
                if (turn + index) % 3 == 0 and worker["active"]:
                    worker["active"] -= 1
                if (turn * 7 + index) % 11 == 0 and worker["pending"]:
                    worker["pending"] -= 1
            payload = request(f"fixed-seed-{turn}", candidates=copy.deepcopy(workers))
            snapshots.append(copy.deepcopy(payload))
            one = self.route(payload)
            two = self.route(copy.deepcopy(payload))
            self.assertEqual(one, two)
            selected = one["selected_candidate_id"]
            trace.append(selected)
            next(worker for worker in workers if worker["id"] == selected)["active"] += 1
            loads = [worker["active"] + worker["pending"] for worker in workers]
            self.assertLessEqual(max(loads) - min(loads), 2)
        self.assertEqual(trace, [self.route(snapshot)["selected_candidate_id"] for snapshot in snapshots])


if __name__ == "__main__":
    unittest.main()
