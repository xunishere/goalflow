from __future__ import annotations

"""Large deterministic differential tests for the public capacity router.

The oracle in this file deliberately uses only standard-library primitives.  It
does not call GoalFlow's parsing or routing helpers, so changes to the router's
internal factoring cannot make these checks tautological.
"""

import copy
import datetime as dt
import hashlib
import itertools
import unittest

from tests.test_load_routing import candidate, gf, request


def _instant(value: str) -> dt.datetime:
    """Small independent RFC3339 normalizer for valid fixture timestamps."""
    return dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _tie(request_id: str, candidate_id: str) -> tuple[str, str]:
    return hashlib.sha256((request_id + ":" + candidate_id).encode("utf-8")).hexdigest(), candidate_id


def oracle(payload: dict) -> dict:
    """Specification-level oracle: eligibility, SHA prefix, and exact ratios."""
    at = _instant(payload["decision_time"])
    required = payload["required"]
    eligible = []
    for worker in payload["candidates"]:
        capacity_ok = worker["max_concurrency"] is None or worker["active"] + worker["pending"] < worker["max_concurrency"]
        cooldown_ok = worker["cooldown_until"] is None or _instant(worker["cooldown_until"]) <= at
        if (worker["enabled"] and worker["healthy"] and not worker["circuit_open"]
                and required["profile"] in worker["profiles"]
                and required["result_profile"] in worker["result_profiles"]
                and capacity_ok and cooldown_ok):
            eligible.append(worker)
    eligible.sort(key=lambda worker: _tie(payload["request_id"], worker["id"]))
    if payload["algorithm"]["name"] == "least_loaded":
        considered = eligible
    else:
        considered = eligible[:payload["algorithm"]["choice_count"]]
    winner = None
    for worker in considered:
        if winner is None:
            winner = worker
            continue
        # No division/floats: compare (load + 1) / weight exactly.
        left = (worker["active"] + worker["pending"] + 1) * winner["weight"]
        right = (winner["active"] + winner["pending"] + 1) * worker["weight"]
        if left < right or (left == right and _tie(payload["request_id"], worker["id"]) < _tie(payload["request_id"], winner["id"])):
            winner = worker
    return {
        "status": "proposed" if winner else "blocked",
        "reason": None if winner else "NO_ELIGIBLE_CAPACITY",
        "eligible_candidate_count": len(eligible),
        "considered_candidate_ids": [worker["id"] for worker in considered],
        "selected_candidate_id": None if winner is None else winner["id"],
    }


class ModelBasedLoadRoutingTests(unittest.TestCase):
    decisions = 0

    @classmethod
    def tearDownClass(cls) -> None:
        # This is intentionally a workload guarantee, not just a collection of examples.
        assert cls.decisions >= 1000, cls.decisions

    def check(self, payload: dict) -> dict:
        self.__class__.decisions += 1
        actual = gf.route_capacity_aware(copy.deepcopy(payload))
        expected = oracle(payload)
        for field, value in expected.items():
            self.assertEqual(actual[field], value, field)
        return actual

    def test_least_loaded_differential_grid(self):
        for turn in range(384):
            workers = []
            for index in range(9):
                state = (turn * 17 + index * 13) % 31
                workers.append(candidate(
                    f"ll-{index}", active=state % 9, pending=(state // 3) % 5,
                    weight=(state % 7) + 1, max_concurrency=None if index % 4 else 3 + state % 8,
                    enabled=index % 7 != 0, healthy=index % 8 != 0,
                    circuit_open=index % 9 == 0,
                    profiles=["Executor"] if index % 5 else ["Reviewer"],
                    result_profiles=["control"] if index % 6 else ["decision"],
                    cooldown_until=None if index % 3 else "2026-08-12T00:00:00Z",
                ))
            self.check(request(f"ll-grid-{turn}", candidates=workers))

    def test_power_of_two_differential_grid(self):
        for turn in range(384):
            workers = []
            for index in range(11):
                state = (turn * 19 + index * 23) % 37
                workers.append(candidate(
                    f"p2-{index}", active=state % 11, pending=(state * 2) % 6,
                    weight=(state % 9) + 1, max_concurrency=None if index % 3 else 4 + state % 9,
                    enabled=index % 10 != 0, healthy=index % 7 != 0, circuit_open=index % 8 == 0,
                    profiles=["Executor", "Reviewer"] if index % 4 else ["Reviewer"],
                    result_profiles=["control", "decision"] if index % 5 else ["evidence"],
                    cooldown_until="2026-08-11T16:00:00-08:00" if index % 6 == 0 else None,
                ))
            self.check(request(f"p2-grid-{turn}", algorithm="power_of_two", choice_count=(turn % 11) + 1, candidates=workers))

    def test_eligibility_cross_product_oracle(self):
        gates = ("enabled", "healthy", "circuit_open", "profile", "result", "capacity", "cooldown")
        for mask in range(128):
            worker = candidate("gate", active=2, pending=1, max_concurrency=9)
            if mask & 1: worker["enabled"] = False
            if mask & 2: worker["healthy"] = False
            if mask & 4: worker["circuit_open"] = True
            if mask & 8: worker["profiles"] = ["Reviewer"]
            if mask & 16: worker["result_profiles"] = ["decision"]
            if mask & 32: worker["max_concurrency"] = 3
            if mask & 64: worker["cooldown_until"] = "2026-08-12T00:00:01+00:00"
            with self.subTest(gates=[gates[i] for i in range(7) if mask & (1 << i)]):
                self.check(request(f"gates-{mask}", candidates=[worker, candidate("fallback", active=20)]))

    def test_p2c_sha_prefix_is_unchanged_by_outside_prefix_workers(self):
        names = [f"prefix-{index}" for index in range(12)]
        for turn in range(64):
            rid = f"prefix-request-{turn}"
            ordered = sorted(names, key=lambda name: _tie(rid, name))
            core = [candidate(name, active=(index * 3 + turn) % 8, weight=(index % 5) + 1) for index, name in enumerate(ordered[:4])]
            baseline = request(rid, algorithm="power_of_two", choice_count=4, candidates=core)
            expanded = copy.deepcopy(baseline)
            expanded["candidates"].extend(candidate(name, active=0, weight=999) for name in ordered[4:])
            left, right = self.check(baseline), self.check(expanded)
            # Eligibility grows, but additions strictly after the SHA-derived
            # P2C prefix cannot alter the candidates evaluated or the winner.
            self.assertEqual(left["considered_candidate_ids"], right["considered_candidate_ids"])
            self.assertEqual(left["selected_candidate_id"], right["selected_candidate_id"])

    def test_score_preserving_individual_integer_scaling(self):
        for turn in range(96):
            base = [candidate(f"scale-{index}", active=(turn + index * 5) % 13, pending=(turn * index) % 4,
                              weight=(index % 6) + 1) for index in range(8)]
            transformed = copy.deepcopy(base)
            for index, worker in enumerate(transformed):
                multiplier = (index + turn) % 7 + 1
                numerator = worker["active"] + worker["pending"] + 1
                worker["active"], worker["pending"], worker["weight"] = numerator * multiplier - 1, 0, worker["weight"] * multiplier
            before = self.check(request(f"scale-{turn}", candidates=base))
            after = self.check(request(f"scale-{turn}", candidates=transformed))
            self.assertEqual(before["selected_candidate_id"], after["selected_candidate_id"])

    def test_active_pending_decomposition_preserves_all_decisions(self):
        for turn in range(80):
            original = [candidate(f"split-{index}", active=(turn * 3 + index) % 12,
                                  pending=(turn + index * 4) % 6, weight=(index % 4) + 1)
                        for index in range(7)]
            shifted = copy.deepcopy(original)
            for index, worker in enumerate(shifted):
                load = worker["active"] + worker["pending"]
                worker["active"], worker["pending"] = (load * (index + 2)) % (load + 1), 0
                worker["pending"] = load - worker["active"]
            for algorithm in ("least_loaded", "power_of_two"):
                left = self.check(request(f"split-{turn}-{algorithm}", algorithm=algorithm, choice_count=3, candidates=original))
                right = self.check(request(f"split-{turn}-{algorithm}", algorithm=algorithm, choice_count=3, candidates=shifted))
                self.assertEqual(left["selected_candidate_id"], right["selected_candidate_id"])

    def test_permutation_invariance_across_multiway_permutations(self):
        workers = [candidate(f"perm-{index}", active=index % 3, pending=index // 3, weight=(index % 4) + 1) for index in range(6)]
        for algorithm in ("least_loaded", "power_of_two"):
            # The first 96 lexicographic permutations are a deterministic,
            # nontrivial sample of the 720 possible input orders.
            baseline = self.check(request("permutation-model", algorithm=algorithm, choice_count=3, candidates=workers))
            for ordering in itertools.islice(itertools.permutations(workers), 96):
                payload = request("permutation-model", algorithm=algorithm, choice_count=3, candidates=list(ordering))
                self.assertEqual(self.check(payload), baseline)

    def test_long_dynamic_state_trace_matches_oracle_for_both_algorithms(self):
        workers = [candidate(f"dyn-{index}", active=index % 3, pending=(index * 2) % 3,
                             weight=(index % 5) + 1, max_concurrency=5 + index % 4)
                   for index in range(10)]
        for turn in range(180):
            for index, worker in enumerate(workers):
                if worker["active"] and (turn + index * 7) % 17 == 0:
                    worker["active"] -= 1
                if worker["pending"] and (turn * 3 + index) % 19 == 0:
                    worker["pending"] -= 1
                worker["healthy"] = (turn + index) % 29 != 0
                worker["cooldown_until"] = "2026-08-12T00:00:01Z" if (turn + index * 3) % 41 == 0 else None
            algorithm = "least_loaded" if turn % 2 == 0 else "power_of_two"
            result = self.check(request(f"dynamic-{turn}", algorithm=algorithm, choice_count=4, candidates=workers))
            if result["selected_candidate_id"] is not None:
                next(worker for worker in workers if worker["id"] == result["selected_candidate_id"])["pending"] += 1


if __name__ == "__main__":
    unittest.main()
