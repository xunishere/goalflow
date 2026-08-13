from __future__ import annotations

"""Independent, deterministic convergence checks for the public router contract."""

import copy
import datetime as dt
import hashlib
import unittest

from tests.test_load_routing import candidate, gf, request


SEMANTIC_FIELDS = (
    "schema_version", "record_type", "request_id", "decision_time", "algorithm",
    "status", "reason", "eligible_candidate_count", "considered_candidate_ids",
    "selected_candidate_id",
)


def _instant(value: str) -> dt.datetime:
    """Normalize valid RFC3339 timestamps without using GoalFlow internals."""
    return dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _tie(request_id: str, candidate_id: str) -> tuple[str, str]:
    return hashlib.sha256(f"{request_id}:{candidate_id}".encode("utf-8")).hexdigest(), candidate_id


def _oracle_detail(payload: dict) -> tuple[list[str], list[str], str | None]:
    """Public routing contract: gates, SHA prefix, and integer score comparison."""
    required = payload["required"]
    at = _instant(payload["decision_time"])
    eligible = []
    for item in payload["candidates"]:
        capacity_ok = item["max_concurrency"] is None or item["active"] + item["pending"] < item["max_concurrency"]
        cooldown_ok = item["cooldown_until"] is None or _instant(item["cooldown_until"]) <= at
        if (item["enabled"] and item["healthy"] and not item["circuit_open"]
                and required["profile"] in item["profiles"]
                and required["result_profile"] in item["result_profiles"]
                and capacity_ok and cooldown_ok):
            eligible.append(item)
    eligible.sort(key=lambda item: _tie(payload["request_id"], item["id"]))
    considered = eligible if payload["algorithm"]["name"] == "least_loaded" else eligible[:payload["algorithm"]["choice_count"]]
    selected = None
    for item in considered:
        if selected is None:
            selected = item
            continue
        left = (item["active"] + item["pending"] + 1) * selected["weight"]
        right = (selected["active"] + selected["pending"] + 1) * item["weight"]
        if left < right or (left == right and _tie(payload["request_id"], item["id"]) < _tie(payload["request_id"], selected["id"])):
            selected = item
    return [item["id"] for item in eligible], [item["id"] for item in considered], None if selected is None else selected["id"]


def oracle(payload: dict) -> dict:
    eligible, considered, selected = _oracle_detail(payload)
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_decision",
        "request_id": payload["request_id"],
        "decision_time": payload["decision_time"],
        "algorithm": copy.deepcopy(payload["algorithm"]),
        "status": "proposed" if selected is not None else "blocked",
        "reason": None if selected is not None else "NO_ELIGIBLE_CAPACITY",
        "eligible_candidate_count": len(eligible),
        "considered_candidate_ids": considered,
        "selected_candidate_id": selected,
    }


def _worker(worker_id: str, index: int, turn: int, **overrides: object) -> dict:
    load = (turn * 11 + index * 7) % 17
    item = candidate(worker_id, active=load // 2, pending=load - load // 2, weight=(turn + index * 3) % 7 + 1)
    item.update(overrides)
    return item


class LoadRoutingConvergenceRound1Tests(unittest.TestCase):
    calls = 0
    EXPECTED_CALLS = 11_776

    @classmethod
    def tearDownClass(cls) -> None:
        # This counts actual public API invocations, not generated examples.
        assert cls.calls >= 10_000, cls.calls
        assert cls.calls == cls.EXPECTED_CALLS, cls.calls

    def check(self, payload: dict) -> dict:
        expected = oracle(payload)
        self.__class__.calls += 1
        actual = gf.route_capacity_aware(copy.deepcopy(payload))
        self.assertEqual(tuple(actual), SEMANTIC_FIELDS)
        self.assertEqual(actual, expected)
        return actual

    def test_p2c_gap_replay_and_dynamic_permutation(self):
        def run(permuted: bool) -> tuple[list[dict], list[int], list[dict]]:
            workers = [candidate(f"gap-{index:02d}") for index in range(16)]
            trace, gaps, states = [], [], []
            for turn in range(1_024):
                ordered = workers[turn % len(workers):] + workers[:turn % len(workers)] if permuted else workers
                result = self.check(request(f"gap-round1-{turn}", algorithm="power_of_two", choice_count=2,
                                            candidates=copy.deepcopy(ordered)))
                trace.append(result)
                selected = result["selected_candidate_id"]
                next(item for item in workers if item["id"] == selected)["active"] += 1
                loads = [item["active"] + item["pending"] for item in workers]
                gaps.append(max(loads) - min(loads))
                states.append(copy.deepcopy(workers))
            return trace, gaps, states

        baseline = run(False)
        replay = run(False)
        permuted = run(True)
        self.assertEqual(replay, baseline)
        self.assertEqual(permuted, baseline)
        self.assertLessEqual(max(baseline[1]), 12)
        self.assertLessEqual(baseline[1][-1], 12)

    def test_evolving_score_dominance_for_both_algorithms(self):
        for algorithm in ("least_loaded", "power_of_two"):
            for turn in range(512):
                workers = [_worker(f"dominance-{index:02d}", index, turn) for index in range(10)]
                payload = request(f"dominance-{algorithm}-{turn}", algorithm=algorithm, choice_count=4, candidates=workers)
                baseline = self.check(payload)
                _, considered, winner = _oracle_detail(payload)
                nonwinner = next(worker_id for worker_id in considered if worker_id != winner)
                mutant = copy.deepcopy(payload)
                target = next(item for item in mutant["candidates"] if item["id"] == nonwinner)
                target["active"] += 29 + turn % 13
                mutated = self.check(mutant)
                self.assertEqual(mutated["considered_candidate_ids"], baseline["considered_candidate_ids"])
                self.assertEqual(mutated["selected_candidate_id"], baseline["selected_candidate_id"])

    def test_common_factor_metamorphism_preserves_finite_capacity_gates(self):
        for algorithm in ("least_loaded", "power_of_two"):
            for turn in range(384):
                original_workers = []
                for index in range(12):
                    maximum = 3 + (index * 5 + turn) % 11
                    load = (turn * 3 + index * 4) % (maximum + 3)
                    original_workers.append(candidate(f"factor-{index:02d}", active=load // 2, pending=load - load // 2,
                                                      weight=(index + turn) % 7 + 1, max_concurrency=maximum))
                payload = request(f"factor-{algorithm}-{turn}", algorithm=algorithm, choice_count=5, candidates=original_workers)
                transformed = copy.deepcopy(payload)
                for index, item in enumerate(transformed["candidates"]):
                    multiplier = (turn + index * 3) % 7 + 1
                    load = item["active"] + item["pending"]
                    # L' = k(L + 1) - 1 and M' = kM: L < M iff L' < M'.
                    item["active"], item["pending"] = multiplier * (load + 1) - 1, 0
                    item["weight"] *= multiplier
                    item["max_concurrency"] *= multiplier
                expected_original = _oracle_detail(payload)
                expected_transformed = _oracle_detail(transformed)
                self.assertEqual(expected_transformed, expected_original)
                left, right = self.check(payload), self.check(transformed)
                self.assertEqual(right["eligible_candidate_count"], left["eligible_candidate_count"])
                self.assertEqual(right["considered_candidate_ids"], left["considered_candidate_ids"])
                self.assertEqual(right["selected_candidate_id"], left["selected_candidate_id"])

    def test_equivalent_offset_encodings_across_cooldown_boundaries(self):
        for turn in range(384):
            hour, minute = 1 + turn // 60, turn % 60
            z_time = f"2026-08-12T{hour:02d}:{minute:02d}:30Z"
            plus_time = f"2026-08-12T{hour + 8:02d}:{minute:02d}:30+08:00"
            for algorithm in ("least_loaded", "power_of_two"):
                common = [
                    candidate("before", active=turn % 5, cooldown_until=f"2026-08-12T{hour:02d}:{minute:02d}:29Z"),
                    candidate("at", active=(turn + 1) % 5, cooldown_until=z_time),
                    candidate("after", active=(turn + 2) % 5, cooldown_until=f"2026-08-12T{hour:02d}:{minute:02d}:31Z"),
                    candidate("open", active=(turn * 3) % 7, pending=turn % 3, weight=turn % 5 + 1),
                ]
                first = request(f"offset-{algorithm}-{turn}", algorithm=algorithm, choice_count=3, candidates=common)
                first["decision_time"] = z_time
                second = copy.deepcopy(first)
                second["decision_time"] = plus_time
                for item in second["candidates"][:3]:
                    second_hour = hour + 8
                    second_value = {"before": 29, "at": 30, "after": 31}[item["id"]]
                    item["cooldown_until"] = f"2026-08-12T{second_hour:02d}:{minute:02d}:{second_value:02d}+08:00"
                left, right = self.check(first), self.check(second)
                for field in ("status", "reason", "eligible_candidate_count", "considered_candidate_ids", "selected_candidate_id", "algorithm"):
                    self.assertEqual(right[field], left[field])

    def test_delayed_completion_event_queue_replay(self):
        def replay() -> tuple[list[dict], list[dict], list[tuple[int, str]], list[tuple[int, str]]]:
            workers = [candidate(f"queue-{index:02d}", weight=index % 5 + 1, max_concurrency=12) for index in range(12)]
            promotions: list[tuple[int, str]] = []
            completions: list[tuple[int, str]] = []
            trace = []
            for turn in range(512):
                for due, worker_id in [event for event in promotions if event[0] == turn]:
                    next(item for item in workers if item["id"] == worker_id)["pending"] -= 1
                    next(item for item in workers if item["id"] == worker_id)["active"] += 1
                    completions.append((turn + 5 + (turn + len(worker_id)) % 7, worker_id))
                promotions = [event for event in promotions if event[0] != turn]
                for due, worker_id in [event for event in completions if event[0] == turn]:
                    next(item for item in workers if item["id"] == worker_id)["active"] -= 1
                completions = [event for event in completions if event[0] != turn]
                algorithm = "least_loaded" if turn % 2 == 0 else "power_of_two"
                result = self.check(request(f"queue-{turn}", algorithm=algorithm, choice_count=4, candidates=workers))
                trace.append(result)
                chosen = result["selected_candidate_id"]
                next(item for item in workers if item["id"] == chosen)["pending"] += 1
                promotions.append((turn + 2 + turn % 4, chosen))
            return trace, workers, promotions, completions

        self.assertEqual(replay(), replay())

    def test_actual_membership_removal_and_immediate_reentry(self):
        for algorithm in ("least_loaded", "power_of_two"):
            workers = [candidate(f"member-{index:02d}", weight=index % 6 + 1) for index in range(12)]
            last_absent = None
            for turn in range(384):
                absent = f"member-{(turn // 2) % len(workers):02d}" if turn % 2 == 0 else None
                current = [item for item in workers if item["id"] != absent]
                payload = request(f"membership-{algorithm}-{turn}", algorithm=algorithm, choice_count=4, candidates=current)
                eligible, considered, _ = _oracle_detail(payload)
                if absent is not None:
                    self.assertNotIn(absent, eligible)
                    self.assertNotIn(absent, considered)
                    last_absent = absent
                elif last_absent is not None:
                    self.assertIn(last_absent, eligible)
                    next(item for item in workers if item["id"] == last_absent)["pending"] += 1
                result = self.check(payload)
                next(item for item in workers if item["id"] == result["selected_candidate_id"])["active"] += 1

    def test_capacity_threshold_oscillation_with_active_and_pending_load(self):
        for algorithm in ("least_loaded", "power_of_two"):
            for turn in range(384):
                workers = []
                for index in range(12):
                    maximum = 3 + index % 5
                    load = maximum - 1 if (turn + index * 2) % 3 else maximum
                    active = (load + turn + index) % (load + 1)
                    workers.append(candidate(f"threshold-{index:02d}", active=active, pending=load - active,
                                             weight=(turn + index) % 7 + 1, max_concurrency=maximum))
                eligible, _, _ = _oracle_detail(request("threshold-probe", candidates=workers))
                choice_count = max(1, min(24, len(eligible) + ((turn % 3) - 1)))
                payload = request(f"threshold-{algorithm}-{turn}", algorithm=algorithm, choice_count=choice_count, candidates=workers)
                result = self.check(payload)
                self.assertEqual(result["eligible_candidate_count"], len(eligible))

    def test_p2c_full_choice_collapses_to_least_loaded(self):
        workers = [candidate(f"full-{index:02d}", weight=index % 7 + 1, max_concurrency=18 + index % 4)
                   for index in range(24)]
        for turn in range(512):
            for index, item in enumerate(workers):
                if item["active"] and (turn + index) % 11 == 0:
                    item["active"] -= 1
                if item["pending"] and (turn * 3 + index) % 13 == 0:
                    item["pending"] -= 1
            route_id = f"full-choice-{turn}"
            p2c_payload = request(route_id, algorithm="power_of_two", choice_count=24, candidates=workers)
            least_payload = request(route_id, algorithm="least_loaded", choice_count=24, candidates=workers)
            p2c, least = self.check(p2c_payload), self.check(least_payload)
            self.assertEqual(p2c["eligible_candidate_count"], least["eligible_candidate_count"])
            self.assertEqual(p2c["considered_candidate_ids"], least["considered_candidate_ids"])
            self.assertEqual(p2c["selected_candidate_id"], least["selected_candidate_id"])
            next(item for item in workers if item["id"] == p2c["selected_candidate_id"])["pending"] += 1


if __name__ == "__main__":
    unittest.main()
