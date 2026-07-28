# GoalFlow

GoalFlow is a Codex-only personal plugin for deterministic, recoverable Goal/Stage/Run orchestration. It ships one Skill, a standard-library Python CLI, five JSON Schemas, policy references, and contract tests. It does not ship hooks, MCP/app services, a daemon, a dispatcher, custom agents, project instructions, or Claude compatibility.

## Install

The personal marketplace entry is `~/.agents/plugins/marketplace.json` and points to `~/plugins/goalflow`. In Codex, install `goalflow@personal`, restart the Desktop app or start a new CLI session, enable GoalFlow, and invoke the GoalFlow skill. Plugin installation itself does not alter any project.

Verify the source bundle before installing:

```bash
python3 ~/.codex/skills/.system/plugin-creator/scripts/validate_plugin.py ~/plugins/goalflow
python3 ~/plugins/goalflow/scripts/goalflow.py --version
python3 ~/plugins/goalflow/tests/test_goalflow.py -v
```

## Initialize a project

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
