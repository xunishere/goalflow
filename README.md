# GoalFlow

GoalFlow contains two local, dependency-free workflow layers:

- a Codex-only personal plugin for deterministic Goal/Stage/Run orchestration; and
- an optional TaskFlow CLI plus reviewable Pi templates for planner/subagent task-state hygiene.

The Codex plugin still installs no hooks, MCP/app services, daemon, dispatcher, custom agents, or project instructions. TaskFlow does not dispatch agents or modify Pi configuration; its templates are examples that must be reviewed and copied manually. No license file is currently included.

## Install

The personal marketplace entry is `~/.agents/plugins/marketplace.json` and points to `~/plugins/goalflow`. In Codex, install `goalflow@personal`, restart the Desktop app or start a new CLI session, enable GoalFlow, and invoke the GoalFlow skill. Plugin installation itself does not alter any project.

Verify the source bundle before installing:

```bash
python3 ~/.codex/skills/.system/plugin-creator/scripts/validate_plugin.py ~/plugins/goalflow
python3 ~/plugins/goalflow/scripts/goalflow.py --version
python3 ~/plugins/goalflow/tests/test_goalflow.py -v
```

## Recoverable subagent tasks

Resolve the task store explicitly or from a workspace, then initialize one bounded task:

```bash
python3 scripts/taskflow.py --workspace /path/to/project root
python3 scripts/taskflow.py --task-root /path/to/task-store init audit-docs \
  --title "Audit docs" --step inventory --step validate
python3 scripts/taskflow.py --task-root /path/to/task-store status
python3 scripts/taskflow.py --task-root /path/to/task-store doctor
```

Resolution priority is `--task-root`, `$GOALFLOW_HOME/tasks`, the nearest Git root's `.pi-tasks`, then `~/.pi-tasks`. Schema v2 records lifecycle states including `blocked`, `canceled`, and `abandoned`, plus heartbeat and workspace identity. Writes are atomic and use a per-task exclusive lock. `done`, `failed`, `canceled`, and `abandoned` are immutable terminal states; use a new task ID rather than silently reopening one.

Task entries and artifact path components must be normal directories/files, not symlinks, Windows junctions, or other reparse points. TaskFlow rejects detected links before reading task state. The task root itself is canonicalized, so an explicitly selected root may resolve through a link, but links beneath that boundary fail closed.

Legacy task migration is dry-run by default and durably backs up each changed state before replacing it in `--apply` mode. Apply mode always requires an explicit `--task-root`; environment, Git, and home discovery are preview-only fallbacks:

```bash
python3 scripts/taskflow.py --task-root /path/to/copied-task-store migrate
python3 scripts/taskflow.py --task-root /path/to/copied-task-store migrate --apply
```

See [docs/pi-task-workflow.md](docs/pi-task-workflow.md), [assets/task-state.schema.json](assets/task-state.schema.json), and [templates/pi/](templates/pi/). Never run migration tests against an active real task store.

## Initialize a Codex GoalFlow project

Initialization is explicit and two phase:

```bash
python3 ~/plugins/goalflow/scripts/goalflow.py --project-root /path/to/project init plan --runtime-id project-flow > /tmp/goalflow-init.json
```

Read the plan and its `plan_sha256`, then apply the saved bytes:

```bash
python3 ~/plugins/goalflow/scripts/goalflow.py --project-root /path/to/project init apply --plan /tmp/goalflow-init.json --confirm-sha <plan_sha256>
```

All ordinary GoalFlow-owned mutable state remains beneath `/path/to/project/.codex-runtime`. Every mutation requires the current `--expected-revision` and fails closed on stale state, hash drift, identity mismatch, path escape, secrets, or lock anomalies.

Use `inspect`, `validate`, `list-goals`, and `recover` for bounded reads. Lifecycle groups are `goal`, `stage`, `run`, `lock`, and `accept`; `--help` lists exact arguments. A writing Run must acquire the global repository writer slot with targets exactly equal to its manifest, then return Level 1 evidence. A different validator records Level 2 acceptance.

## Migration safety

GoalFlow v1 migrates only completed or explicitly quiesced legacy snapshots. The user must stop all legacy sessions and keep them stopped through cutover. GoalFlow performs two hash checks and fails closed on detected drift, but Codex cannot mechanically fence an unaware stale session.

Migration is caller-bounded, copy-only, and tombstone-first. It never scans for legacy truth. Use `migrate classify`, `attest-quiescence`, `preflight`, `stage`, `validate`, and `cutover` only with a separately reviewed plan that grants exact authority over every named checkpoint and routing path. `rollback` deliberately refuses without a separately authorized exact restore plan.

## Runtime model

`.codex-runtime/state.json` is the sole checkpoint. Goal records are canonical, content-addressed immutable objects; each mutation publishes objects first and atomically replaces the checkpoint last. The mutation mutex and repository writer slot have no lease and are never stolen based on age. Recovery follows references only and reports one next action.

See the Skill references for the full contract, runtime layout, capability profiles, and migration boundary.
