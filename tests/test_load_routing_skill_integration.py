from __future__ import annotations

import copy
import importlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "goalflow.py"


class LoadRoutingSkillIntegrationTests(unittest.TestCase):
    @staticmethod
    def host_candidate(target: str = "slot-a", **overrides: object) -> dict:
        candidate = {
            "target": target, "profiles": ["Explorer"], "resultProfiles": ["decision"],
            "weight": 1, "active": 0, "pending": 0, "maxConcurrency": 4,
            "enabled": True, "healthy": True, "circuitOpen": False, "cooldownUntil": None,
        }
        candidate.update(overrides)
        return candidate

    @staticmethod
    def forged_proposal(request: dict, *, selected: str, considered: list[str] | None = None,
                        eligible_count: int | None = None) -> dict:
        candidate_ids = [candidate["id"] for candidate in request["candidates"]]
        return {
            "schema_version": 1,
            "record_type": "goalflow_route_decision",
            "request_id": request["request_id"],
            "decision_time": request["decision_time"],
            "algorithm": request["algorithm"],
            "status": "proposed",
            "reason": None,
            "eligible_candidate_count": (
                len(candidate_ids) if eligible_count is None else eligible_count
            ),
            "considered_candidate_ids": candidate_ids if considered is None else considered,
            "selected_candidate_id": selected,
        }

    def run_route_cli(self, request: dict) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            request_path = Path(directory) / "goalflow-route-request.json"
            request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(CLI), "route", "--request", str(request_path)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                timeout=10,
            )
        return completed

    def invoke_real_route(self, request: dict) -> dict:
        completed = self.run_route_cli(request)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_skill_routes_before_multi_candidate_leaf_creation(self) -> None:
        skill = (ROOT / "skills" / "goalflow" / "SKILL.md").read_text(encoding="utf-8")
        required = (
            "goalflow route --request <file>",
            "two or more compatible candidates",
            "before creating the host-native leaf agent",
            "selected_candidate_id",
            "NO_ELIGIBLE_CAPACITY",
        )
        for phrase in required:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, skill)

    def test_skill_requires_fresh_trusted_capacity_snapshot(self) -> None:
        skill = (ROOT / "skills" / "goalflow" / "SKILL.md").read_text(encoding="utf-8")
        required = (
            "fresh host-observed snapshot",
            "active",
            "pending",
            "max_concurrency",
            "circuit_open",
            "cooldown_until",
            "does not reserve capacity",
        )
        for phrase in required:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, skill)

    def test_skill_defines_distinct_model_and_capacity_protocols_in_dispatch_order(self) -> None:
        skill = (ROOT / "skills" / "goalflow" / "SKILL.md").read_text(encoding="utf-8")
        section = skill.split("### Select a host-native candidate", 1)[1].split(
            "For every direct document or image content operation", 1
        )[0]
        ordered = (
            "model, reasoning effort, role, or agent identity",
            "not a GoalFlow capacity request",
            "Never pass that router's request or RoutePlan to `goalflow route`",
            "build a separate `goalflow_route_request`",
            "validate the returned decision",
            "immediately re-observe host admission state",
            "create the host-native leaf agent using exactly `selected_candidate_id`",
        )
        cursor = -1
        for phrase in ordered:
            with self.subTest(phrase=phrase):
                position = section.find(phrase)
                self.assertGreater(position, cursor)
                cursor = position

    def test_simulated_host_consumes_decision_before_spawn_and_load_flip_changes_target(self) -> None:
        adapter = importlib.import_module("tests.simulated_host_routing")
        base = [
            {
                "target": "slot-a", "profiles": ["Explorer"], "resultProfiles": ["decision"],
                "weight": 1, "active": 0, "pending": 0, "maxConcurrency": 4,
                "enabled": True, "healthy": True, "circuitOpen": False, "cooldownUntil": None,
            },
            {
                "target": "slot-b", "profiles": ["Explorer"], "resultProfiles": ["decision"],
                "weight": 1, "active": 2, "pending": 0, "maxConcurrency": 4,
                "enabled": True, "healthy": True, "circuitOpen": False, "cooldownUntil": None,
            },
        ]
        spawned: list[str] = []
        requests: list[dict] = []

        def invoke(request: dict) -> dict:
            requests.append(copy.deepcopy(request))
            return self.invoke_real_route(request)

        first = adapter.route_then_spawn(
            base, request_id="host-route-flip-a", decision_time="2026-08-23T07:00:00Z",
            required_profile="Explorer", result_profile="decision",
            invoke_route=invoke, reobserve=lambda: copy.deepcopy(base), spawn=spawned.append,
        )
        flipped = copy.deepcopy(base)
        flipped[0]["active"], flipped[1]["active"] = 2, 0
        second = adapter.route_then_spawn(
            flipped, request_id="host-route-flip-b", decision_time="2026-08-23T07:00:01Z",
            required_profile="Explorer", result_profile="decision",
            invoke_route=invoke, reobserve=lambda: copy.deepcopy(flipped), spawn=spawned.append,
        )

        self.assertEqual(set(requests[0]), {
            "schema_version", "record_type", "request_id", "decision_time",
            "algorithm", "required", "candidates",
        })
        self.assertEqual(set(requests[0]["candidates"][0]), {
            "id", "profiles", "result_profiles", "weight", "active", "pending",
            "max_concurrency", "enabled", "healthy", "circuit_open", "cooldown_until",
        })
        self.assertEqual(first["events"], [
            ("route", "host-route-flip-a"),
            ("decision_validated", "slot-a"),
            ("spawn", "slot-a"),
        ])
        self.assertEqual(second["events"], [
            ("route", "host-route-flip-b"),
            ("decision_validated", "slot-b"),
            ("spawn", "slot-b"),
        ])
        self.assertEqual(spawned, ["slot-a", "slot-b"])
        self.assertEqual(first["spawned_target"], first["decision"]["selected_candidate_id"])
        self.assertEqual(second["spawned_target"], second["decision"]["selected_candidate_id"])

    def test_simulated_host_fails_closed_without_spawn(self) -> None:
        adapter = importlib.import_module("tests.simulated_host_routing")
        full = [{
            "target": "slot-a", "profiles": ["Explorer"], "resultProfiles": ["decision"],
            "weight": 1, "active": 1, "pending": 0, "maxConcurrency": 1,
            "enabled": True, "healthy": True, "circuitOpen": False, "cooldownUntil": None,
        }]
        spawned: list[str] = []
        blocked = adapter.route_then_spawn(
            full, request_id="host-route-blocked", decision_time="2026-08-23T07:01:00Z",
            required_profile="Explorer", result_profile="decision",
            invoke_route=self.invoke_real_route, spawn=spawned.append,
        )
        self.assertEqual(blocked["decision"]["status"], "blocked")
        self.assertEqual(blocked["decision"]["reason"], "NO_ELIGIBLE_CAPACITY")
        self.assertIsNone(blocked["spawned_target"])
        self.assertEqual(spawned, [])

        valid = self.invoke_real_route({
            "schema_version": 1, "record_type": "goalflow_route_request",
            "request_id": "host-route-valid", "decision_time": "2026-08-23T07:02:00Z",
            "algorithm": {"name": "least_loaded", "choice_count": 2},
            "required": {"profile": "Explorer", "result_profile": "decision"},
            "candidates": [{
                "id": "slot-a", "profiles": ["Explorer"], "result_profiles": ["decision"],
                "weight": 1, "active": 0, "pending": 0, "max_concurrency": 1,
                "enabled": True, "healthy": True, "circuit_open": False, "cooldown_until": None,
            }],
        })
        bad_decisions = []
        mismatched = copy.deepcopy(valid)
        mismatched["request_id"] = "another-request"
        bad_decisions.append(mismatched)
        unknown = copy.deepcopy(valid)
        unknown["selected_candidate_id"] = "unknown-slot"
        bad_decisions.append(unknown)
        impossible_count = copy.deepcopy(valid)
        impossible_count["eligible_candidate_count"] = 2
        bad_decisions.append(impossible_count)
        bad_decisions.append("not-an-object")
        for decision in bad_decisions:
            with self.subTest(decision=decision):
                with self.assertRaises(adapter.SimulatedHostRoutingError):
                    adapter.route_then_spawn(
                        [{**full[0], "active": 0}], request_id="host-route-valid",
                        decision_time="2026-08-23T07:02:00Z", required_profile="Explorer",
                        result_profile="decision", invoke_route=lambda _request, value=decision: value,
                        spawn=spawned.append,
                    )
                self.assertEqual(spawned, [])

    def test_simulated_host_rechecks_capacity_before_spawn(self) -> None:
        adapter = importlib.import_module("tests.simulated_host_routing")
        initial = [{
            "target": "slot-a", "profiles": ["Explorer"], "resultProfiles": ["decision"],
            "weight": 1, "active": 0, "pending": 0, "maxConcurrency": 1,
            "enabled": True, "healthy": True, "circuitOpen": False, "cooldownUntil": None,
        }]
        changed = copy.deepcopy(initial)
        changed[0]["active"] = 1
        spawned: list[str] = []
        with self.assertRaises(adapter.SimulatedHostRoutingError):
            adapter.route_then_spawn(
                initial, request_id="host-route-race", decision_time="2026-08-23T07:03:00Z",
                required_profile="Explorer", result_profile="decision",
                invoke_route=self.invoke_real_route, reobserve=lambda: changed,
                spawn=spawned.append,
            )
        self.assertEqual(spawned, [])

        stable = adapter.route_then_spawn(
            initial, request_id="host-route-stable", decision_time="2026-08-23T07:03:01Z",
            required_profile="Explorer", result_profile="decision",
            invoke_route=self.invoke_real_route, reobserve=lambda: copy.deepcopy(initial),
            spawn=spawned.append,
        )
        self.assertEqual(stable["spawned_target"], "slot-a")
        self.assertEqual(spawned, ["slot-a"])

        spawned.clear()
        with self.assertRaises(adapter.SimulatedHostRoutingError):
            adapter.route_then_spawn(
                initial, request_id="host-route-observe-error", decision_time="2026-08-23T07:03:02Z",
                required_profile="Explorer", result_profile="decision",
                invoke_route=self.invoke_real_route,
                reobserve=lambda: (_ for _ in ()).throw(OSError("snapshot unavailable")),
                spawn=spawned.append,
            )
        self.assertEqual(spawned, [])

    def test_simulated_host_requires_reobserver_before_every_proposed_spawn(self) -> None:
        adapter = importlib.import_module("tests.simulated_host_routing")
        snapshot = [self.host_candidate()]
        spawned: list[str] = []
        with self.assertRaises(adapter.SimulatedHostRoutingError):
            adapter.route_then_spawn(
                snapshot, request_id="host-route-no-reobserver",
                decision_time="2026-08-23T07:04:00Z",
                required_profile="Explorer", result_profile="decision",
                invoke_route=self.invoke_real_route, spawn=spawned.append,
            )
        self.assertEqual(spawned, [])

    def test_simulated_host_rejects_semantically_impossible_proposals(self) -> None:
        adapter = importlib.import_module("tests.simulated_host_routing")
        decision_time = "2026-08-23T07:05:00Z"
        ineligible_snapshots = {
            "disabled": [self.host_candidate(enabled=False)],
            "unhealthy": [self.host_candidate(healthy=False)],
            "circuit-open": [self.host_candidate(circuitOpen=True)],
            "saturated": [self.host_candidate(active=4)],
            "incompatible-profile": [self.host_candidate(profiles=["Reviewer"])],
            "incompatible-result": [self.host_candidate(resultProfiles=["artifact"])],
            "cooling": [self.host_candidate(cooldownUntil="2026-08-23T07:05:01Z")],
        }
        for label, snapshot in ineligible_snapshots.items():
            spawned: list[str] = []

            def invoke(request: dict) -> dict:
                return self.forged_proposal(request, selected="slot-a")

            with self.subTest(label=label):
                with self.assertRaises(adapter.SimulatedHostRoutingError):
                    adapter.route_then_spawn(
                        snapshot, request_id=f"host-route-forged-{label}",
                        decision_time=decision_time, required_profile="Explorer",
                        result_profile="decision", invoke_route=invoke,
                        reobserve=lambda value=copy.deepcopy(snapshot): copy.deepcopy(value),
                        spawn=spawned.append,
                    )
                self.assertEqual(spawned, [])

        eligible = [
            self.host_candidate("slot-a", active=0),
            self.host_candidate("slot-b", active=3),
        ]
        forged_cases = {
            "wrong-considered-set": lambda request: self.forged_proposal(
                request, selected="slot-a", considered=["slot-a"], eligible_count=2,
            ),
            "wrong-winner": lambda request: self.forged_proposal(
                request, selected="slot-b", considered=["slot-a", "slot-b"], eligible_count=2,
            ),
        }
        for label, invoke in forged_cases.items():
            spawned = []
            with self.subTest(label=label):
                with self.assertRaises(adapter.SimulatedHostRoutingError):
                    adapter.route_then_spawn(
                        eligible, request_id=f"host-route-forged-{label}",
                        decision_time=decision_time, required_profile="Explorer",
                        result_profile="decision", invoke_route=invoke,
                        reobserve=lambda: copy.deepcopy(eligible), spawn=spawned.append,
                    )
                self.assertEqual(spawned, [])

    def test_cli_identifies_route_codex_protocol_mismatch(self) -> None:
        route_codex_request = {
            "policy_version": "1.3-design-terra-sol", "request_id": "route-request-1",
            "decision_time": "2026-08-23T07:06:00Z", "current_task_id": "task-1",
            "stage_id": "stage-1", "run_id": "run-1", "active_agent_ids": [],
            "mode": "default", "objective": "review routing", "task_class": "REVIEW",
            "features": {}, "feature_evidence": {}, "source_conflict": False,
            "authority": {}, "source_precedence": [], "acceptance_checks": [],
            "context_manifest": [], "dependencies": [], "writer_lock": None,
            "fork": {},
            "required_capabilities": {
                "terminal": [], "planner": [], "executor": [], "verifier": [],
            },
            "host": {}, "cooldowns": [],
            "subject_run_id": "subject-run", "subject_executor_agent_id": "executor",
            "subject_execution_stopped": True, "subject_result_ref": "/tmp/result.json",
            "subject_result_sha256": "0" * 64, "subject_writer_lock_reconciled": True,
        }
        route_roles = ("terminal", "planner", "executor", "verifier")
        ready_nested_plan = {
            "roles": {
                "terminal": {
                    "profile_id": "sol_reviewer",
                    "capabilities": ["bounded_manifest_read", "review_existing_evidence"],
                },
                "planner": None, "executor": None, "verifier": None,
            },
            "models": {role: "gpt-5.6-sol" if role == "terminal" else None for role in route_roles},
            "efforts": {role: "high" if role == "terminal" else None for role in route_roles},
            "agent_ids": {
                role: "route-agent:terminal:" + "a" * 64 if role == "terminal" else None
                for role in route_roles
            },
            "subject_run_id": "subject-run",
            "subject_executor_agent_id": "subject-executor",
            "subject_execution_stopped": True,
            "subject_result_ref": "/tmp/result.json",
            "subject_result_sha256": "0" * 64,
            "subject_writer_lock_reconciled": True,
        }
        route_codex_plan = {
            "current_task_id": "task-1", "policy_version": "1.3-design-terra-sol",
            "reason": "PRIMARY", "risk_band": "MODERATE",
            "route_plan": ready_nested_plan,
            "run_id": "run-1", "score": 49, "stage_id": "stage-1", "status": "READY",
        }
        null_nested_plan = {
            "roles": {role: None for role in route_roles},
            "models": {role: None for role in route_roles},
            "efforts": {role: None for role in route_roles},
            "agent_ids": {role: None for role in route_roles},
            "subject_run_id": None, "subject_executor_agent_id": None,
            "subject_execution_stopped": None, "subject_result_ref": None,
            "subject_result_sha256": None, "subject_writer_lock_reconciled": None,
        }
        failure_statuses = (
            "BLOCK", "WAIT_OR_BLOCK", "UNAVAILABLE", "BLOCK_AND_REPACKET",
            "ABSTAIN_TO_PARENT",
        )
        failure_plans = tuple({
            **route_codex_plan,
            "status": status,
            "reason": "TEST_FAILURE",
            "risk_band": None,
            "score": None,
            "route_plan": copy.deepcopy(null_nested_plan),
        } for status in failure_statuses)
        wrong_protocols = (route_codex_request, route_codex_plan, *failure_plans)
        for wrong_protocol in wrong_protocols:
            with self.subTest(keys=sorted(wrong_protocol)):
                completed = self.run_route_cli(wrong_protocol)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, "")
                self.assertEqual(
                    completed.stderr,
                    "goalflow: route request protocol mismatch: route-codex-subagents request/RoutePlan "
                    "is not goalflow_route_request\n",
                )

        generic_protocols = (
            {"unexpected": "schema"},
            {
                "policy_version": "1.3-design-terra-sol", "current_task_id": "task-1",
                "task_class": "SCOUT", "features": {}, "host": {},
            },
            {**route_codex_request, "unexpected": True},
            {**route_codex_plan, "unexpected": True},
            {**route_codex_request, "policy_version": "unrelated-protocol"},
            {**route_codex_request, "task_class": "UNKNOWN"},
            {**route_codex_request, "subject_run_id": 123},
            {**route_codex_request, "subject_execution_stopped": "true"},
            {**route_codex_request, "subject_result_sha256": "not-a-digest"},
            {**route_codex_request, "required_capabilities": []},
            {**route_codex_request, "cooldowns": {}},
            {**route_codex_plan, "route_plan": []},
            {**route_codex_plan, "status": "UNKNOWN"},
            {
                **route_codex_plan,
                "route_plan": {**ready_nested_plan, "subject_run_id": 123},
            },
            {
                **route_codex_plan,
                "route_plan": {**ready_nested_plan, "subject_execution_stopped": "true"},
            },
            {
                **route_codex_plan,
                "route_plan": {
                    **ready_nested_plan,
                    "agent_ids": {**ready_nested_plan["agent_ids"], "terminal": 123},
                },
            },
            {
                **route_codex_plan,
                "route_plan": {
                    **ready_nested_plan,
                    "roles": {key: value for key, value in ready_nested_plan["roles"].items()
                              if key != "verifier"},
                },
            },
            {
                **route_codex_plan,
                "route_plan": {
                    **ready_nested_plan,
                    "models": {**ready_nested_plan["models"], "terminal": None},
                },
            },
            {
                **route_codex_plan,
                "route_plan": {**ready_nested_plan, "subject_result_sha256": "not-a-digest"},
            },
            {**route_codex_plan, "score": True},
        )
        for generic_protocol in generic_protocols:
            with self.subTest(generic_keys=sorted(generic_protocol)):
                generic = self.run_route_cli(generic_protocol)
                self.assertEqual(generic.returncode, 2)
                self.assertEqual(generic.stdout, "")
                self.assertEqual(generic.stderr, "goalflow: route request schema is invalid\n")

    def test_public_docs_describe_the_pure_routing_contract(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        architecture = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        routing_doc = ROOT / "docs" / "load-routing.md"
        self.assertIn("docs/load-routing.md", readme)
        self.assertIn("goalflow.py route --request", readme)
        self.assertTrue(routing_doc.is_file())
        contract = routing_doc.read_text(encoding="utf-8")
        self.assertIn("goalflow_route_request", contract)
        self.assertIn("power_of_two", contract)
        self.assertIn("NO_ELIGIBLE_CAPACITY", contract)
        self.assertIn("route-codex-subagents", contract)
        self.assertIn("must never be passed to `goalflow route`", contract)
        self.assertIn("native creation tool cannot address `selected_candidate_id`", contract)
        self.assertIn("pure proposal", architecture)
        self.assertNotIn("host-neutral dispatch", architecture)

    def test_release_gap_no_longer_claims_route_skill_is_unexercised(self) -> None:
        gaps = (ROOT / "COVERAGE_GAPS.md").read_text(encoding="utf-8")
        self.assertNotIn("route-skill integration", gaps)


if __name__ == "__main__":
    unittest.main()
