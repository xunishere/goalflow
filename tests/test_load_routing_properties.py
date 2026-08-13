from __future__ import annotations

import copy
import itertools
import unittest

from tests.test_load_routing import candidate, gf, request, tie_break


class LoadRoutingPropertyTests(unittest.TestCase):
    def route(self, value: dict) -> dict:
        return gf.route_capacity_aware(value)

    def test_huge_ratios_follow_exact_cross_multiplication(self):
        n = 10 ** 100
        workers = [candidate("low", active=n - 1, weight=n), candidate("high", active=n, weight=n)]
        payload = request(candidates=workers)
        result = self.route(payload)
        # Direct pairwise comparison avoids any floating-point approximation.
        self.assertLess((workers[0]["active"] + 1) * workers[1]["weight"],
                        (workers[1]["active"] + 1) * workers[0]["weight"])
        self.assertEqual(result["selected_candidate_id"], "low")

    def test_power_of_two_is_permutation_invariant_with_ineligible_candidates(self):
        eligible = [candidate(name, active=index) for index, name in enumerate(("a", "b", "c", "d", "e", "f"))]
        ineligible = [candidate("off", enabled=False), candidate("wrong", profiles=["Reviewer"])]
        baseline = self.route(request("permuted", algorithm="power_of_two", choice_count=2,
                                      candidates=eligible + ineligible))
        for ordering in itertools.permutations(eligible):
            result = self.route(request("permuted", algorithm="power_of_two", choice_count=2,
                                        candidates=list(ordering) + ineligible))
            self.assertEqual(result, baseline)

    def test_choice_count_is_clipped_to_eligible_population(self):
        payload = request(algorithm="power_of_two", choice_count=24,
                          candidates=[candidate("a"), candidate("b"), candidate("off", enabled=False)])
        result = self.route(payload)
        self.assertEqual(result["eligible_candidate_count"], 2)
        self.assertEqual(len(result["considered_candidate_ids"]), 2)

    def test_weighted_capacity_transition(self):
        payload = request(candidates=[candidate("small", active=0, max_concurrency=1),
                                      candidate("large", active=10, weight=10, max_concurrency=12)])
        self.assertEqual(self.route(payload)["selected_candidate_id"], "small")
        payload["candidates"][0]["active"] = 1
        result = self.route(payload)
        self.assertEqual(result["selected_candidate_id"], "large")
        self.assertNotIn("small", result["considered_candidate_ids"])

    def test_pending_only_saturates_capacity(self):
        payload = request(candidates=[candidate("pending-full", pending=3, max_concurrency=3), candidate("open")])
        result = self.route(payload)
        self.assertEqual(result["selected_candidate_id"], "open")
        self.assertEqual(result["eligible_candidate_count"], 1)

    def test_timezone_cooldown_recovery(self):
        cooling = candidate("cooling", cooldown_until="2026-08-12T08:00:01+08:00")
        self.assertEqual(self.route(request(candidates=[cooling]))["status"], "blocked")
        recovered = copy.deepcopy(cooling)
        recovered["cooldown_until"] = "2026-08-12T08:00:00+08:00"
        self.assertEqual(self.route(request(candidates=[recovered]))["selected_candidate_id"], "cooling")

    def test_compatibility_recovery(self):
        worker = candidate("worker", profiles=["Reviewer"], result_profiles=["decision"])
        self.assertEqual(self.route(request(candidates=[worker]))["status"], "blocked")
        worker["profiles"] = ["Executor"]
        worker["result_profiles"] = ["control"]
        self.assertEqual(self.route(request(candidates=[worker]))["selected_candidate_id"], "worker")

    def test_deterministic_power_of_two_churn(self):
        def run_trace() -> list[str]:
            workers = [candidate(f"w{i}") for i in range(6)]
            trace = []
            for turn in range(60):
                payload = request(f"p2c-{turn}", algorithm="power_of_two", choice_count=2, candidates=copy.deepcopy(workers))
                first, second = self.route(payload), self.route(copy.deepcopy(payload))
                self.assertEqual(first, second)
                trace.append(first["selected_candidate_id"])
                next(item for item in workers if item["id"] == first["selected_candidate_id"])["active"] += 1
            return trace
        self.assertEqual(run_trace(), run_trace())

    def test_maximal_legal_output_shape(self):
        payload = request("z" * 128, choice_count=24, candidates=[candidate("c" + str(i).zfill(3) + "x" * 124) for i in range(24)])
        result = self.route(payload)
        self.assertEqual(len(result["considered_candidate_ids"]), 24)
        self.assertLessEqual(len(gf.canonical_bytes(result)), gf.MAX_ROUTE_RESULT_BYTES)

    def test_all_unavailable_maximal_shape(self):
        payload = request(choice_count=24, candidates=[candidate("c" + str(i).zfill(3) + "x" * 124, enabled=False) for i in range(24)])
        result = self.route(payload)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["eligible_candidate_count"], 0)
        self.assertEqual(result["considered_candidate_ids"], [])
        self.assertLessEqual(len(gf.canonical_bytes(result)), gf.MAX_ROUTE_RESULT_BYTES)


if __name__ == "__main__":
    unittest.main()
