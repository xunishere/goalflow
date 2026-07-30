# GoalFlow

GoalFlow is one local, dependency-free workflow product for Pi and Codex. It combines deterministic Goal/Stage/Run orchestration with recoverable per-task execution records; both hosts use the same Python core and the same `goalflow` CLI.

GoalFlow is not a scheduler and installs no daemon, hook, MCP server, dispatcher, or custom agent. No license file is currently included.

## Host entry points

### Pi package

Pi reads the root `package.json` manifest and loads `extensions/goalflow.ts` plus `skills/goalflow/SKILL.md`:

```bash
pi -e /path/to/goalflow                 # isolated trial
pi install git:github.com/xunishere/goalflow
```

The extension registers `/goalflow` and the `goalflow_task` tool. Both delegate to `scripts/goalflow.py`; the skill also documents direct CLI use. Pi project trust rules apply. GoalFlow never writes Pi settings, credentials, sessions, or user configuration.

### Codex plugin

The existing `.codex-plugin/plugin.json` entry loads the same GoalFlow skill and core. Install `goalflow@personal` from the configured personal marketplace, then restart Codex or begin a new session. Plugin installation itself does not alter projects.

## Recoverable task records

Every task is a direct child directory containing `state.json`, `artifacts/`, and a temporary `.state.lock` while mutating:

```bash
python3 scripts/goalflow.py task --workspace /path/to/project root
python3 scripts/goalflow.py task --task-root /safe/task-store init audit-docs \
  --title "Audit docs" --step inventory --step validate
python3 scripts/goalflow.py task --task-root /safe/task-store status
python3 scripts/goalflow.py task --task-root /safe/task-store doctor
```

Task states include `pending`, `running`, `blocked`, `done`, `failed`, `canceled`, and `abandoned`. Terminal states are immutable. Mutations use an exclusive non-lease lock and atomic state replacement. Links, junctions, reparse points, artifact drift, orphan artifacts, stale heartbeats, held/malformed/unsafe locks with owner data, duplicate identities, resource-budget exhaustion, schema errors, and broken GoalFlow associations are reported or rejected. Doctor is read-only and never removes a crash lock.

A task can be associated natively with an existing runtime graph:

```bash
python3 scripts/goalflow.py --project-root /path/to/project task \
  --task-root /safe/task-store init implementation-a --title "Implement A" \
  --goal-id release --stage-id implementation --run-id worker-a
```

`task done` is execution bookkeeping only. It requires every declared step to be closed as `done`, `skipped`, or `canceled`; illegal step regressions and timestamp disorder are rejected. It never writes a Run Result, passes validation, accepts a Run, succeeds a Stage, completes a Goal, or supplies assessment/final approval. Legacy-v1 Goal bindings additionally require global `--compatibility-mode legacy-v1`.

### Task-root strategy

Resolution order is:

1. explicit `--task-root`;
2. `GOALFLOW_TASK_ROOT`;
3. `GOALFLOW_HOME/tasks`;
4. an existing host store in the workspace (Codex only after bounded runtime-index and project-identity verification);
5. host default: Pi uses the Git root's `.pi-tasks`, a verified initialized Codex GoalFlow project uses `.codex-runtime/tasks`;
6. safe fallback: Git-root `.pi-tasks`, then `~/.pi-tasks` outside Git.

Use `--host pi|codex|auto` to make cross-host intent explicit. Before runtime initialization, explicit Codex selection safely uses project `.pi-tasks` and does not create `.codex-runtime`, so either clean-project initialization order works. An explicit root is always portable across hosts. Existing standalone schema-v2 task stores remain readable in place. Non-migration commands require the directory name to equal `state.task_id`. Legacy normalization is dry-run by default; apply requires an explicit root, compares exact source bytes, preserves repaired source identity, and creates a durable sibling backup:

```bash
python3 scripts/goalflow.py task --task-root /path/to/copied-store migrate
python3 scripts/goalflow.py task --task-root /path/to/copied-store migrate --apply
```

See [architecture](docs/architecture.md), the [AI Orchestration Roadmap](docs/ai-orchestration-roadmap.md), [task records](docs/task-records.md), [task migration](docs/task-migration.md), and [Pi usage](docs/pi.md).

## Goal/Stage/Run runtime

Initialization remains explicit and two phase:

```bash
python3 scripts/goalflow.py --project-root /path/to/project init plan \
  --runtime-id project-flow > /tmp/goalflow-init.json
python3 scripts/goalflow.py --project-root /path/to/project init apply \
  --plan /tmp/goalflow-init.json --confirm-sha <plan_sha256>
```

The existing `.codex-runtime` format and commands remain compatible. Every mutation uses `--expected-revision` and fails closed on stale state, drift, identity mismatch, unsafe paths, secrets, or lock anomalies. If `plan/orchestration/state.json` exists, initialization refuses to create a second authority. An initialized runtime also fails closed unless that exact legacy checkpoint is hash-bound by an active or incident migration; Codex task-root discovery applies the same guard.

`inspect`, `validate`, `list-goals`, `recover`, and `outputs --goal-id <id>` are read operations. Plain `recover` retains the pre-0.4 response fields and action values. `recover --compact` adds the 16 KiB versioned view: it reports one current Run only when unambiguous and emits a terminal handoff capsule recommending a new Pi/Codex task or session. `outputs` exposes only project deliverables from the current policy-accepted assurance snapshot; legacy-v1 uses its explicit independent acceptance record. It returns pages capped at 32 KiB with `--offset`/`--limit`; every page after the first must repeat the prior page's `view_digest`, so a changed accepted view fails closed instead of duplicating or skipping entries. Inputs, run artifacts, claimed evidence, logs, and object-store paths are excluded.

New Goals use assurance format 2 and the built-in `paper-review-v1` policy unless an explicit content-addressed custom policy is supplied. Required validation, immutable snapshots, advisory assessment, and final human self-attestation remain the success authority. A caller-written passed check or completed task cannot bypass these gates. Legacy GoalFlow v1 remains behind explicit compatibility and migration entry points.

Keep homogeneous micro-fixes with one observable objective, one exact target set, and shared checks in one Executor Run. Format 2 keeps this as orchestration guidance rather than adding a second batch schema; validation, snapshot, assessment, and approval remain the authoritative gates.

See `skills/goalflow/references/` for the runtime contract, roles, assurance, layout, and legacy control-plane migration boundary.

## Verification

```bash
python3 -m compileall -q scripts tests
python3 -m unittest discover -s tests -v
python3 scripts/goalflow.py --help
python3 scripts/goalflow.py task --help
```

Pi package smoke tests should use `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`, `PI_OFFLINE=1`, and a temporary working directory, snapshot those config directories before/after, and exercise the registered tool through isolated RPC/provider plumbing. The extension uses Pi's official 50 KiB/2,000-line truncation helpers and does not impose a generic hard process timeout. Do not test against real Pi configuration or an active task store.
