---
name: goalflow
description: Use when a Codex project needs a recoverable multi-Goal workflow with ordered Stages, bounded leaf Runs, exact writer ownership, independent validation, or fail-closed migration from a legacy control plane.
---

# GoalFlow

GoalFlow is an orchestration skill, not a scheduler. It keeps mutable workflow data beneath the selected project's `.codex-runtime` and uses the deterministic standard-library CLI at `../../scripts/goalflow.py`. Plugin installation never edits a project, installs agents, or creates hooks.

## Respond concisely

- Answer only the questions the user explicitly asks.
- Add explanation only when the user requests it or when it is necessary for correctness, safety, or resolving a critical ambiguity.
- Do not volunteer background, alternatives, roadmaps, extra suggestions, or repeated known information.
- After executing a task, report only the necessary results, verification results, and blockers.
- Ask a question only when a critical ambiguity prevents safe execution; otherwise proceed within the explicit scope.

## Start safely

1. Resolve and trust the intended project root. Never infer it from an arbitrary writable directory.
2. Run `python3 <plugin-root>/scripts/goalflow.py --project-root <root> inspect`.
3. If the runtime is absent, offer `init plan`; apply only the exact returned plan hash with `init apply --plan <file> --confirm-sha <hash>`.
4. Name a Goal explicitly. `selected_goal_id` is only a UI cursor and may be used only when it is unambiguous.
5. Before each mutation, pass the current `--expected-revision`. Treat revision, hash, lock, containment, and identity failures as blockers.

## Orchestrate one bounded Run

Read [contract.md](references/contract.md), [runtime-layout.md](references/runtime-layout.md), [roles.md](references/roles.md), and [assurance.md](references/assurance.md). Prepare one Run with one observable objective, a bounded manifest, exact inputs and outputs, authority, constraints, checks, and a leaf role. Use an available Codex native agent whose capability matches the profile; GoalFlow does not auto-install or dispatch custom agents.

For a writer, acquire the repository writer slot with the same Goal/Stage/Run identity and exact sorted targets before starting. New Goals are always assurance format 2. Legacy Goals exist only through explicit compatibility/migration and retain the distinct Validator Run and `accept record` path.

Do not use Executor status as the final-review trigger. After the subject Result exists, use `assurance validation-run` for required checks; manual `validation-record` is self-attested and does not satisfy the default gate. Create the complete policy-derived snapshot, then record advisory assessment and final human self-attestation against that exact snapshot. Do not invoke a model automatically. Latest same-category decisions supersede older ones. Rebuild and reassess after scoped drift; never carry approval forward. Treat every actor/separation label as `self_attested_unverified`, not authenticated identity.

Never claim that a prepared Run is queued or scheduled. Never let a leaf re-delegate or modify the Goal graph. Never read secrets or broaden a manifest silently.

## Recover

Use `recover --goal-id <id>` after interruption. Recovery follows only `.codex-runtime/state.json` and its named immutable objects. It does not scan directories, select by timestamp, or resume a cross-session running Run. Follow the single reported next action.

## Migrate

Read [migration.md](references/migration.md) before any legacy operation. Migration requires a bounded caller-supplied authority plan, explicit quiescence attestation, exact write permission for the legacy checkpoint/routing paths, and two matching snapshot hashes. Active, uncertain, incomplete, locked, or drifting inputs fail closed.

## Boundaries

- No daemon, queue, dispatcher, watchdog, MCP server, invented hook, or Claude compatibility layer.
- No automatic writes to `AGENTS.md`, `.codex/agents`, or business files.
- No mutation outside `.codex-runtime` except exact paths in a separately confirmed migration or Executor Run.
- Detailed evidence belongs in the Run artifact root; bounded control records remain small.
