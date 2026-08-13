from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LoadRoutingSkillIntegrationTests(unittest.TestCase):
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
        self.assertIn("pure proposal", architecture)
        self.assertNotIn("host-neutral dispatch", architecture)

    def test_release_gap_no_longer_claims_route_skill_is_unexercised(self) -> None:
        gaps = (ROOT / "COVERAGE_GAPS.md").read_text(encoding="utf-8")
        self.assertNotIn("route-skill integration", gaps)


if __name__ == "__main__":
    unittest.main()
