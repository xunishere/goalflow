# Capability profiles

| Profile | Authority | Result |
|---|---|---|
| Explorer | Bounded read-only evidence | Evidence and short result |
| Planner | Bounded design/planning outputs | Declared artifacts and short result |
| Executor | Exact locked targets and Run artifacts | Level 1 evidence; normally `needs_review` |
| Reviewer | Read-only semantic review of one subject | Findings and recommendation |
| Validator | Independent checks of one subject | `accept`, `revise`, `reject`, or `blocked` |

Profiles describe capabilities, not installed agent files. The GoalFlow skill may select a supported native Codex agent that satisfies a profile. Plugin installation does not add `.codex/agents/*.toml` or modify `AGENTS.md`.

Every leaf reads only its Run record, immutable manifest, and bounded inputs; verifies full identity and hashes; stays inside declared authority; preserves unrelated changes; refuses secrets; does not re-delegate; and returns a bounded result. Explorers, reviewers, and validators never implement fixes. Executors never accept themselves. The validator must use a different Run and actor/session identity from the subject Executor.
