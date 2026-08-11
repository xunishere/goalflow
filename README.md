# GoalFlow

GoalFlow is one local, dependency-free workflow product. It combines deterministic Goal/Stage/Run orchestration, recoverable per-task execution records, and bounded parent-context handoffs through one Python core and CLI; host-specific adapters are optional entry points.

GoalFlow is not a scheduler and installs no daemon, hook, MCP server, dispatcher, or custom agent. No license file is currently included.

## Requirements

Python 3.11 or newer (the core uses `datetime.UTC`). There is no third-party runtime dependency. If the default `python3` on `PATH` is older, name a newer interpreter explicitly — `python3.13 scripts/goalflow.py ...` — or set `GOALFLOW_PYTHON` for the Pi extension.

At this commit, native CPython on Windows can run basic JSON/help/host-loading checks but lacks the secure `dir_fd`/no-follow descriptor combination required for GoalFlow task-store I/O; those operations fail closed. Use a validated POSIX Python/filesystem environment for task/runtime operations and read the platform boundaries in the [Pi](docs/pi.md#platform-and-task-store-limitations) or [Codex](docs/codex.md#platform-and-security-limits) guide.

## Host entry points

Host deployment has distinct source, registration/installation, loading, template, and project-runtime layers. A file in the repository is not proof that a host installed or loaded it.

### Pi package

Pi reads the root `package.json` manifest and loads only `extensions/goalflow.ts` plus `skills/`:

```bash
pi -e <absolute-path-to-goalflow>                         # temporary trial
pi install git:github.com/xunishere/goalflow@<reviewed-ref>
```

The extension registers `/goalflow` and the `goalflow_task` tool; both delegate to `scripts/goalflow.py`. [`templates/pi/`](templates/pi/) is a separate set of optional, manually deployed planner/agent policies. `pi install` does not copy those templates or install Pi's official subagent example, which is a separate prerequisite. Pi project trust rules apply. See the detailed [Pi deployment guide](docs/pi.md) and [template deployment guide](templates/pi/README.md).

GoalFlow runtime code never writes Pi settings, credentials, sessions, context files, or templates. The explicit `pi install` host command does add the package source to user or project settings.

### Codex plugin

[`.codex-plugin/plugin.json`](.codex-plugin/plugin.json) declares the shared `skills/` directory and interface metadata. It declares no hook, MCP server, app, custom agent, marketplace, or installer. This repository does not contain a Codex marketplace manifest, so a reviewed local checkout must first be registered in a host-owned personal/local marketplace. Install it using the marketplace's actual name, then start a new thread:

```bash
codex plugin add goalflow@<marketplace-name>
```

`goalflow@personal` is valid only when the configured marketplace is actually named `personal` and points at the reviewed checkout. Plugin installation itself does not alter projects; `.codex-runtime` initialization remains explicit. See the detailed [Codex deployment guide](docs/codex.md).

### Claude Code plugin

`.claude-plugin/plugin.json` loads the same skill and core, and `.claude-plugin/marketplace.json` lets the repository act as its own single-plugin marketplace:

```bash
claude plugin marketplace add xunishere/goalflow    # or a local clone path
claude plugin install goalflow@goalflow
```

Restart Claude Code or begin a new session afterwards — plugins are loaded at session start, so a running session will not pick up a freshly installed one. The skill invokes `python3 <plugin-root>/scripts/goalflow.py` directly, so no shell wrapper named `goalflow` is required. Plugin installation itself does not alter projects, and GoalFlow registers no command, hook, agent, or MCP server.

Repository-level agent guidance lives in [CLAUDE.md](CLAUDE.md), which Claude Code loads automatically when this repository is the working directory. The singular [AGENT.md](AGENT.md) is a contributor-facing pointer, not a deployed `AGENTS.md`; downstream Pi planner guidance is the manually deployed [`templates/pi/AGENTS.md`](templates/pi/AGENTS.md).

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

See [architecture](docs/architecture.md), the [AI Orchestration Roadmap](docs/ai-orchestration-roadmap.md), [task records](docs/task-records.md), [task migration](docs/task-migration.md), the [Pi deployment guide](docs/pi.md), the [Pi template guide](templates/pi/README.md), and the [Codex deployment guide](docs/codex.md).

## Goal/Stage/Run runtime

Initialization remains explicit and two phase:

```bash
python3 scripts/goalflow.py --project-root /path/to/project init plan \
  --runtime-id project-flow > /tmp/goalflow-init.json
python3 scripts/goalflow.py --project-root /path/to/project init apply \
  --plan /tmp/goalflow-init.json --confirm-sha <plan_sha256>
```

The existing `.codex-runtime` format and commands remain compatible. Every new Run selects a parent-facing Result projection before dispatch: `control` (the 2 KiB default), `decision` (8 KiB), or explicit/on-demand `evidence` (16 KiB). Evidence expands structured item/reference capacity, not long excerpts; known embedded payload carriers fail closed. Full reports remain Run artifacts; checkpoint responses return only the Result reference, digest, byte count, and selected profile. Runs created before this field remain on the legacy Result validation path. Every mutation uses `--expected-revision` and fails closed on stale state, drift, identity mismatch, unsafe paths, secrets, or lock anomalies. If `plan/orchestration/state.json` exists, initialization refuses to create a second authority. An initialized runtime also fails closed unless that exact legacy checkpoint is hash-bound by an active or incident migration; Codex task-root discovery applies the same guard.

`inspect`, `validate`, `list-goals`, `recover`, and `outputs --goal-id <id>` are read operations. Plain `recover` is now the 8 KiB bounded view; `--compact` is a compatibility alias, while `--legacy-full` explicitly requests the pre-0.4 fields. It reports one current Run only when unambiguous and emits a terminal handoff capsule recommending a new host task or session. `outputs` exposes only metadata for project deliverables from the current policy-accepted assurance snapshot; legacy-v1 uses its explicit independent acceptance record. It returns pages capped at 32 KiB with `--offset`/`--limit`; every page after the first must repeat the prior page's `view_digest`, so a changed accepted view fails closed instead of duplicating or skipping entries. Inputs, run artifacts, claimed evidence, logs, and object-store paths are excluded.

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

Pi package smoke tests should use `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`, `PI_OFFLINE=1`, and a temporary working directory, snapshot those config directories before/after, and exercise the registered tool through isolated RPC/provider plumbing. The extension uses Pi's official truncation helpers, caps model-facing task output at 8 KiB/200 lines while retaining full output by locator, and does not impose a generic hard process timeout. Do not test against real Pi configuration or an active task store.

## Deterministic source packaging

Build a lightweight, offline source ZIP without VCS metadata, caches, build products, GoalFlow/Codex control-plane history, or recognized secret-bearing files:

```bash
python3 scripts/goalflow_pack.py --source /path/to/goalflow --output /path/to/goalflow.zip
python3 tests/test_goalflow_pack.py
```

The packer always emits one safe top-level root with fixed ordering and metadata, so identical safe inputs produce byte-identical ZIPs and SHA-256 values. It fails closed on unsafe names, traversal/absolute archive forms, symbolic links/reparse points, hard-link or case aliases, and special files. Packaging is an export only: it does not weaken or replace GoalFlow's normal identity, input-hash, writer-lock, validation, snapshot, assessment, or approval gates. See [packaging guidance](skills/goalflow/references/packaging.md).
