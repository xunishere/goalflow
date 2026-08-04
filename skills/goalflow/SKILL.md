---
name: goalflow
description: Use when a Pi, Codex, or Claude Code project needs recoverable task execution records or a multi-Goal workflow with ordered Stages, bounded Runs, exact writer ownership, independent validation, and fail-closed recovery or migration.
---

# GoalFlow

GoalFlow is one orchestration product, not a scheduler. It uses the deterministic standard-library CLI at `../../scripts/goalflow.py`: Goal/Stage/Run authority remains beneath the selected project's `.codex-runtime`, while every delegated task has its own `state.json`, `artifacts/`, and safe lock in a host-resolved task store. The same core serves Pi, Codex, and Claude Code; package/plugin installation never edits a project, installs agents, or creates hooks.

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

## Record one recoverable task

Use `goalflow task init|heartbeat|update|step|artifact|status|doctor|migrate` (invoke the Python script directly when no shell wrapper named `goalflow` is installed). Pi defaults to the nearest Git root's `.pi-tasks`; Codex uses `.codex-runtime/tasks` only after verifying a valid runtime index and project identity, otherwise it safely falls back to project `.pi-tasks`. Prefer explicit `--task-root` for automation and every migration apply. `GOALFLOW_TASK_ROOT`, then `GOALFLOW_HOME/tasks`, override host discovery.

Bind a task at creation with `--goal-id`, optional `--stage-id`, and optional `--run-id`. GoalFlow validates the referenced runtime graph and records the project/runtime identity; legacy-v1 binding requires global `--compatibility-mode legacy-v1`. A task becoming `done` requires all declared steps in `done|skipped|canceled` and is execution bookkeeping only: it never creates a Run Result, passes validation, succeeds a Stage, completes a Goal, or supplies assessment/approval. Use the GoalFlow acceptance flow below for those decisions.

Each task directory and every state/lock/artifact path component must be a normal non-reparse entry, and non-migration commands require directory/state identity equality. Never reopen a terminal task or regress a terminal step; create a new task ID. Use `doctor` for stale heartbeat, schema, association, resource, artifact drift/orphan, and held/malformed/unsafe lock findings; never auto-delete a lock. Existing schema-v2 task records remain readable; use dry-run `task migrate` and review its exact-byte-guarded durable backup before apply.

## Orchestrate one bounded Run

Read [contract.md](references/contract.md), [runtime-layout.md](references/runtime-layout.md), [roles.md](references/roles.md), and [assurance.md](references/assurance.md). Prepare one Run with one observable objective, a bounded manifest, exact inputs and outputs, authority, constraints, checks, and a leaf role. Use an available host-native agent whose capability matches the profile; GoalFlow does not auto-install or dispatch custom agents.

For a writer, acquire the repository writer slot with the same Goal/Stage/Run identity and exact sorted targets before starting. New Goals are always assurance format 2. Legacy Goals exist only through explicit compatibility/migration and retain the distinct Validator Run and `accept record` path.

Do not use Executor status as the final-review trigger. After the subject Result exists, use `assurance validation-run` for required checks; manual `validation-record` is self-attested and does not satisfy the default gate. Create the complete policy-derived snapshot, then record advisory assessment and final human self-attestation against that exact snapshot. Do not invoke a model automatically. Latest same-category decisions supersede older ones. Rebuild and reassess after scoped drift; never carry approval forward. Treat every actor/separation label as `self_attested_unverified`, not authenticated identity.

Never claim that a prepared Run is queued or scheduled. Never let a leaf re-delegate or modify the Goal graph. Never read secrets or broaden a manifest silently.

## Recover

Use `recover --goal-id <id>` after interruption. Recovery follows only `.codex-runtime/state.json` and its named immutable objects. It does not scan directories, select by timestamp, or resume a cross-session running Run. Follow the single reported next action.

## Migrate

Read [migration.md](references/migration.md) before any legacy operation. Migration requires a bounded caller-supplied authority plan, explicit quiescence attestation, exact write permission for the legacy checkpoint/routing paths, and two matching snapshot hashes. Active, uncertain, incomplete, locked, or drifting inputs fail closed.

## Boundaries

- No daemon, queue, dispatcher, watchdog, MCP server, invented hook, second workflow product, or alternate branded CLI.
- No automatic writes to `AGENTS.md`, `.codex/agents`, or business files.
- No mutation outside `.codex-runtime` except exact paths in a separately confirmed migration or Executor Run.
- Detailed evidence belongs in the Run artifact root; bounded control records remain small.
