from __future__ import annotations

"""Third-round exhaustive and algebraic checks for the public route contract."""

import copy
import datetime as dt
import hashlib
import itertools
import unittest

from tests.test_load_routing import candidate, gf, request


SEMANTIC_FIELDS = (
    "schema_version", "record_type", "request_id", "decision_time", "algorithm",
    "status", "reason", "eligible_candidate_count", "considered_candidate_ids",
    "selected_candidate_id",
)


def _instant(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _tie(request_id: str, candidate_id: str) -> tuple[str, str]:
    digest = hashlib.sha256(f"{request_id}:{candidate_id}".encode("utf-8")).hexdigest()
    return digest, candidate_id


def _compare(left: dict, right: dict, request_id: str) -> int:
    """Compare exact normalized scores, then the public deterministic tie key."""
    left_cross = (left["active"] + left["pending"] + 1) * right["weight"]
    right_cross = (right["active"] + right["pending"] + 1) * left["weight"]
    if left_cross < right_cross:
        return -1
    if left_cross > right_cross:
        return 1
    left_tie, right_tie = _tie(request_id, left["id"]), _tie(request_id, right["id"])
    return (left_tie > right_tie) - (left_tie < right_tie)


def _oracle_parts(payload: dict) -> tuple[list[dict], list[dict], dict | None]:
    required = payload["required"]
    decision_time = _instant(payload["decision_time"])
    eligible = []
    for item in payload["candidates"]:
        load = item["active"] + item["pending"]
        capacity_ok = item["max_concurrency"] is None or load < item["max_concurrency"]
        cooldown_ok = item["cooldown_until"] is None or _instant(item["cooldown_until"]) <= decision_time
        if (item["enabled"] and item["healthy"] and not item["circuit_open"]
                and required["profile"] in item["profiles"]
                and required["result_profile"] in item["result_profiles"]
                and capacity_ok and cooldown_ok):
            eligible.append(item)
    eligible.sort(key=lambda item: _tie(payload["request_id"], item["id"]))
    if payload["algorithm"]["name"] == "least_loaded":
        considered = eligible
    else:
        considered = eligible[:payload["algorithm"]["choice_count"]]
    selected = None
    for item in considered:
        if selected is None or _compare(item, selected, payload["request_id"]) < 0:
            selected = item
    return eligible, considered, selected


def _oracle(payload: dict) -> dict:
    eligible, considered, selected = _oracle_parts(payload)
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_decision",
        "request_id": payload["request_id"],
        "decision_time": payload["decision_time"],
        "algorithm": copy.deepcopy(payload["algorithm"]),
        "status": "proposed" if selected is not None else "blocked",
        "reason": None if selected is not None else "NO_ELIGIBLE_CAPACITY",
        "eligible_candidate_count": len(eligible),
        "considered_candidate_ids": [item["id"] for item in considered],
        "selected_candidate_id": None if selected is None else selected["id"],
    }


def _catalog_worker(worker_id: str, state: tuple) -> dict:
    weight, active, pending, maximum, gate = state
    item = candidate(
        worker_id,
        weight=weight,
        active=active,
        pending=pending,
        max_concurrency=maximum,
    )
    if gate == "disabled":
        item["enabled"] = False
    elif gate == "unhealthy":
        item["healthy"] = False
    elif gate == "circuit":
        item["circuit_open"] = True
    elif gate == "profile":
        item["profiles"] = ["Reviewer"]
    elif gate == "result":
        item["result_profiles"] = ["decision"]
    elif gate == "cooldown":
        item["cooldown_until"] = "2026-08-12T00:00:01Z"
    return item


class LoadRoutingConvergenceRound3Tests(unittest.TestCase):
    route_calls = 0
    EXPECTED_ROUTE_CALLS = 22_408

    @classmethod
    def tearDownClass(cls) -> None:
        assert cls.route_calls >= 20_000, cls.route_calls
        assert cls.route_calls == cls.EXPECTED_ROUTE_CALLS, cls.route_calls

    def check(self, payload: dict) -> dict:
        expected = _oracle(payload)
        self.__class__.route_calls += 1
        actual = gf.route_capacity_aware(copy.deepcopy(payload))
        self.assertEqual(tuple(actual), SEMANTIC_FIELDS)
        self.assertEqual(actual, expected)
        return actual

    def test_exhaustive_three_worker_state_lattice(self):
        states = (
            (1, 0, 0, 1, "open"),
            (2, 1, 0, 3, "open"),
            (3, 0, 1, 3, "open"),
            (1, 1, 1, 2, "open"),
            (2, 0, 0, 1, "disabled"),
            (3, 2, 0, 4, "unhealthy"),
            (1, 0, 2, 3, "circuit"),
            (2, 1, 1, 4, "profile"),
        )
        for state_index, state_vector in enumerate(itertools.product(states, repeat=3)):
            workers = [_catalog_worker(f"e3-{index}", state) for index, state in enumerate(state_vector)]
            for algorithm in ("least_loaded", "power_of_two"):
                for choice_count in range(1, 4):
                    payload = request(
                        f"e3-{state_index}-{algorithm}-{choice_count}",
                        algorithm=algorithm,
                        choice_count=choice_count,
                        candidates=workers,
                    )
                    self.check(payload)

    def test_exhaustive_four_worker_state_lattice(self):
        states = (
            (1, 0, 0, 2, "open"),
            (2, 1, 0, 3, "open"),
            (3, 0, 1, 1, "open"),
            (1, 1, 1, 4, "result"),
            (2, 0, 2, 4, "cooldown"),
        )
        for state_index, state_vector in enumerate(itertools.product(states, repeat=4)):
            workers = [_catalog_worker(f"e4-{index}", state) for index, state in enumerate(state_vector)]
            for algorithm in ("least_loaded", "power_of_two"):
                for choice_count in range(1, 5):
                    payload = request(
                        f"e4-{state_index}-{algorithm}-{choice_count}",
                        algorithm=algorithm,
                        choice_count=choice_count,
                        candidates=workers,
                    )
                    self.check(payload)

    def test_power_of_two_prefixes_are_nested_and_best_score_never_worsens(self):
        for turn in range(192):
            workers = [
                candidate(
                    f"prefix-{index:02d}",
                    active=(turn * 5 + index * 7) % 13,
                    pending=(turn * 3 + index * 11) % 5,
                    weight=(turn + index * 5) % 9 + 1,
                    max_concurrency=40 + index % 3,
                )
                for index in range(24)
            ]
            previous = None
            previous_selected = None
            by_id = {item["id"]: item for item in workers}
            for choice_count in range(1, 25):
                payload = request(
                    f"nested-prefix-{turn}",
                    algorithm="power_of_two",
                    choice_count=choice_count,
                    candidates=workers,
                )
                actual = self.check(payload)
                current = actual["considered_candidate_ids"]
                if previous is not None:
                    self.assertEqual(current[:-1], previous)
                    chosen = by_id[actual["selected_candidate_id"]]
                    prior = by_id[previous_selected]
                    chosen_cross = (chosen["active"] + chosen["pending"] + 1) * prior["weight"]
                    prior_cross = (prior["active"] + prior["pending"] + 1) * chosen["weight"]
                    self.assertLessEqual(chosen_cross, prior_cross)
                previous = current
                previous_selected = actual["selected_candidate_id"]

    def test_least_loaded_ignores_every_choice_count_semantically(self):
        for turn in range(192):
            workers = []
            for index in range(24):
                load = (turn * 13 + index * 17) % 19
                maximum = max(1, load) if (turn + index) % 7 == 0 else load + 2 + index % 3
                item = candidate(
                    f"least-{index:02d}",
                    active=(turn + index * 3) % (load + 1),
                    pending=0,
                    weight=(turn * 2 + index) % 11 + 1,
                    max_concurrency=maximum,
                )
                item["pending"] = load - item["active"]
                if (turn + index * 5) % 23 == 0:
                    item["enabled"] = False
                workers.append(item)
            baseline = None
            for choice_count in range(1, 25):
                actual = self.check(request(
                    f"least-choice-{turn}",
                    algorithm="least_loaded",
                    choice_count=choice_count,
                    candidates=workers,
                ))
                semantic = (actual["considered_candidate_ids"], actual["selected_candidate_id"])
                if baseline is None:
                    baseline = semantic
                else:
                    self.assertEqual(semantic, baseline)

    def test_score_translation_by_integer_weight_multiple(self):
        for turn in range(256):
            original = []
            for index in range(12):
                load = (turn * 7 + index * 5) % 17
                maximum = max(1, load) if (turn + index) % 8 == 0 else load + 1 + index % 4
                active = (turn * 3 + index) % (load + 1)
                original.append(candidate(
                    f"translate-{index:02d}",
                    active=active,
                    pending=load - active,
                    weight=(turn + index * 3) % 9 + 1,
                    max_concurrency=maximum,
                ))
            translated = copy.deepcopy(original)
            constant = turn % 11 + 1
            for item in translated:
                increment = constant * item["weight"]
                item["active"] += increment
                item["max_concurrency"] += increment
            for algorithm in ("least_loaded", "power_of_two"):
                original_result = self.check(request(
                    f"translation-{algorithm}-{turn}", algorithm=algorithm,
                    choice_count=7, candidates=original,
                ))
                translated_result = self.check(request(
                    f"translation-{algorithm}-{turn}", algorithm=algorithm,
                    choice_count=7, candidates=translated,
                ))
                self.assertEqual(
                    (translated_result["eligible_candidate_count"], translated_result["considered_candidate_ids"],
                     translated_result["selected_candidate_id"]),
                    (original_result["eligible_candidate_count"], original_result["considered_candidate_ids"],
                     original_result["selected_candidate_id"]),
                )

    def test_arbitrary_ineligible_insertions_leave_semantic_decision_unchanged(self):
        gates = ("disabled", "unhealthy", "circuit", "profile", "result", "cooldown")
        for turn in range(256):
            baseline_workers = [
                candidate(
                    f"stable-{index:02d}",
                    active=(turn + index * 7) % 15,
                    pending=(turn * index) % 4,
                    weight=(turn * 3 + index * 5) % 13 + 1,
                    max_concurrency=30,
                )
                for index in range(12)
            ]
            additions = []
            for index, gate in enumerate(gates):
                state = (97 - index, 0, 0, 1, gate)
                additions.append(_catalog_worker(f"excluded-{turn}-{index}", state))
            for algorithm in ("least_loaded", "power_of_two"):
                route_id = f"ineligible-insertion-{algorithm}-{turn}"
                baseline = self.check(request(
                    route_id, algorithm=algorithm, choice_count=8, candidates=baseline_workers,
                ))
                expanded = self.check(request(
                    route_id, algorithm=algorithm, choice_count=8,
                    candidates=additions[::2] + baseline_workers[::-1] + additions[1::2],
                ))
                self.assertEqual(
                    (expanded["eligible_candidate_count"], expanded["considered_candidate_ids"],
                     expanded["selected_candidate_id"]),
                    (baseline["eligible_candidate_count"], baseline["considered_candidate_ids"],
                     baseline["selected_candidate_id"]),
                )

    def test_strictly_unique_global_best_is_request_id_independent(self):
        workers = [candidate("unique-best", active=0, pending=0, weight=23)]
        workers.extend(
            candidate(f"unique-other-{index:02d}", active=3 + index, pending=index % 4, weight=index % 5 + 1)
            for index in range(23)
        )
        for turn in range(512):
            actual = self.check(request(
                f"unique-request-{turn}", algorithm="least_loaded",
                choice_count=turn % 24 + 1, candidates=workers[turn % 24:] + workers[:turn % 24],
            ))
            self.assertEqual(actual["selected_candidate_id"], "unique-best")

    def test_capacity_expansion_only_adds_eligibility_and_follows_oracle(self):
        for turn in range(256):
            original = []
            for index in range(16):
                load = (turn * 11 + index * 7) % 13
                maximum = max(1, load + ((turn + index * 3) % 5 - 2))
                item = candidate(
                    f"capacity-{index:02d}",
                    active=(turn + index) % (load + 1),
                    pending=0,
                    weight=(turn + index * 2) % 7 + 1,
                    max_concurrency=maximum,
                )
                item["pending"] = load - item["active"]
                if (turn + index) % 19 == 0:
                    item["healthy"] = False
                original.append(item)
            expanded = copy.deepcopy(original)
            for index, item in enumerate(expanded):
                item["max_concurrency"] += 1 + (turn * 3 + index) % 5
            for algorithm in ("least_loaded", "power_of_two"):
                route_id = f"capacity-expansion-{algorithm}-{turn}"
                original_payload = request(
                    route_id, algorithm=algorithm, choice_count=9, candidates=original,
                )
                expanded_payload = request(
                    route_id, algorithm=algorithm, choice_count=9, candidates=expanded,
                )
                original_eligible, _, _ = _oracle_parts(original_payload)
                expanded_eligible, _, _ = _oracle_parts(expanded_payload)
                self.assertLessEqual(
                    {item["id"] for item in original_eligible},
                    {item["id"] for item in expanded_eligible},
                )
                self.check(original_payload)
                self.check(expanded_payload)

    def test_exact_comparator_is_antisymmetric_and_transitive(self):
        request_id = "comparator-laws"
        states = [
            candidate(f"law-{index}", active=(index * 5) % 8, pending=(index * 3) % 4,
                      weight=index % 7 + 1)
            for index in range(12)
        ]
        for left in states:
            self.assertEqual(_compare(left, left, request_id), 0)
            for right in states:
                self.assertEqual(_compare(left, right, request_id), -_compare(right, left, request_id))
        for first, second, third in itertools.product(states, repeat=3):
            if _compare(first, second, request_id) <= 0 and _compare(second, third, request_id) <= 0:
                self.assertLessEqual(_compare(first, third, request_id), 0)

    def test_deterministic_replay_is_permutation_invariant(self):
        for turn in range(64):
            workers = [
                candidate(
                    f"permutation-{index}",
                    active=(turn * 7 + index * 11) % 17,
                    pending=(turn + index * 5) % 6,
                    weight=(turn * 2 + index * 3) % 9 + 1,
                    max_concurrency=30,
                )
                for index in range(3)
            ]
            for algorithm in ("least_loaded", "power_of_two"):
                baseline = None
                for ordering in itertools.permutations(workers):
                    payload = request(
                        f"permutation-replay-{algorithm}-{turn}", algorithm=algorithm,
                        choice_count=2, candidates=list(ordering),
                    )
                    first, replayed = self.check(payload), self.check(payload)
                    self.assertEqual(replayed, first)
                    if baseline is None:
                        baseline = first
                    else:
                        self.assertEqual(first, baseline)


if __name__ == "__main__":
    unittest.main()
