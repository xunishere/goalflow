# CLAUDE.md

Agent guidance for working **on the GoalFlow repository itself**. For optional Pi guidance that a user may explicitly deploy **to downstream projects**, see [`templates/pi/AGENTS.md`](templates/pi/AGENTS.md) and [`templates/pi/README.md`](templates/pi/README.md). For the runtime contract, see [`skills/goalflow/SKILL.md`](skills/goalflow/SKILL.md) and [`skills/goalflow/references/`](skills/goalflow/references/).

## What this repository is

GoalFlow is one local, dependency-free workflow product. It combines deterministic Goal/Stage/Run orchestration with recoverable per-task execution records. Pi, Codex, and Claude Code all load the **same** Python core and the same `goalflow` CLI.

GoalFlow is **not** a scheduler. It installs no daemon, hook, MCP server, dispatcher, or custom agent. No license file is currently included.

**Requires Python 3.11+** (the core uses `datetime.UTC`); there is no third-party runtime dependency. Verify the interpreter before concluding that a CLI invocation is broken: on a host whose default `python3` is older, `import goalflow_tasks` fails at `from datetime import UTC`. Name a newer interpreter explicitly (`python3.13 scripts/goalflow.py ...`) or set `GOALFLOW_PYTHON` for the Pi extension.

Native CPython on Windows lacks the secure `dir_fd`/no-follow descriptor combination required by this commit's task-store I/O, so task operations that open a store fail closed. Git Bash does not change Python's capabilities. Run task/runtime operations in a validated POSIX Python/filesystem environment; basic manifest/help/host-loading success on Windows is not end-to-end evidence. See the Pi/Codex platform sections.

## Layout

| Path | Role |
| --- | --- |
| `scripts/goalflow.py` | Goal/Stage/Run runtime CLI (standard library only) |
| `scripts/goalflow_tasks.py` | Recoverable task-record core |
| `skills/goalflow/SKILL.md` | The single skill loaded by every host |
| `skills/goalflow/references/` | Runtime contract, roles, assurance, layout, migration |
| `extensions/goalflow.ts` | Pi extension registering `/goalflow` and the `goalflow_task` tool |
| `.codex-plugin/plugin.json` | Codex plugin manifest |
| `.claude-plugin/plugin.json` | Claude Code plugin manifest |
| `.claude-plugin/marketplace.json` | Claude Code marketplace entry (repo doubles as its own marketplace) |
| `CLAUDE.md` | This file — repository-level agent guidance, auto-loaded by Claude Code |
| `AGENT.md` | Singular contributor-facing pointer to `CLAUDE.md`; not a deployed `AGENTS.md` |
| `assets/schemas/` | JSON schemas for goal, stage, run, snapshot, validation, approval records |
| `templates/pi/` | Optional Pi planner/subagent source templates; manual deployment only |
| `docs/` | Architecture, task records/migration, Pi/Codex deployment, roadmap |
| `tests/` | `unittest` suites for both core scripts |

All three manifests point at the same `./skills/` directory. A change to `SKILL.md` changes behavior on every host — do not fork it per host.

## Host entry points

### Pi package

Pi reads the root `package.json` manifest and loads only `extensions/goalflow.ts` plus `skills/`:

```bash
pi -e <absolute-path-to-goalflow>
pi install git:github.com/xunishere/goalflow@<reviewed-ref>
```

The extension registers `/goalflow` and the `goalflow_task` tool. Both delegate to `scripts/goalflow.py`. Pi project trust rules apply. `templates/pi/` is not a package resource: a user must review/merge it separately, and Pi's official subagent example is an external prerequisite. GoalFlow runtime never writes Pi settings, credentials, sessions, context files, or templates; the explicit `pi install` command does write host package settings. See [`docs/pi.md`](docs/pi.md) and [`templates/pi/README.md`](templates/pi/README.md).

### Codex plugin

`.codex-plugin/plugin.json` declares the shared skill and interface metadata, not a marketplace or installer. The repository has no Codex marketplace manifest. Register a reviewed local checkout in a host-owned personal/local marketplace, install `goalflow@<actual-marketplace-name>`, then start a new thread. Do not assume the marketplace is named `personal`. Plugin installation does not create `.codex-runtime`, install agents, or alter projects. See [`docs/codex.md`](docs/codex.md).

### Claude Code plugin

`.claude-plugin/plugin.json` loads the same skill and core; `.claude-plugin/marketplace.json` lets the repository act as its own single-plugin marketplace.

```bash
claude plugin marketplace add xunishere/goalflow   # or a local path
claude plugin install goalflow@goalflow
```

The skill invokes `python3 <plugin-root>/scripts/goalflow.py` directly; no shell wrapper named `goalflow` is required. Plugin installation itself does not alter projects.

## Rules when acting as an agent in this repository

1. **Resolve the project root explicitly.** Never infer it from an arbitrary writable directory. Start with `python3 scripts/goalflow.py --project-root <root> inspect`.
2. **Two-phase init only.** Offer `init plan`, then apply the exact returned plan hash via `init apply --plan <file> --confirm-sha <hash>`.
3. **Every mutation carries `--expected-revision`.** Stale state, drift, identity mismatch, unsafe paths, secrets, and lock anomalies fail closed. Treat any such failure as a blocker, not a retry.
4. **Standard library only** in `scripts/`. The core has no third-party runtime dependency; keep it that way.
5. **`task done` is bookkeeping only.** It never writes a Run Result, passes validation, accepts a Run, succeeds a Stage, completes a Goal, or supplies assessment/approval.
6. **Never reopen a terminal task or regress a terminal step.** Terminal states (`done`, `failed`, `canceled`, `abandoned`) are immutable; create a new task ID instead.
7. **Never auto-delete a lock.** `doctor` is read-only and never removes a crash lock.
8. **Do not add** a daemon, queue, dispatcher, watchdog, MCP server, invented hook, second workflow product, or alternate branded CLI.
9. **Do not write** `AGENTS.md`, `.codex/agents`, or business files automatically, and do not mutate anything outside `.codex-runtime` except exact paths in a separately confirmed migration or Executor Run.
10. **Keep evidence out of control records.** Detailed evidence belongs in the Run artifact root; bounded control records stay small.
11. **Never commit** credentials, private keys, tokens, session exports, database dumps, raw production logs, internal addresses, or real task directories.

## Recoverable task records

Every task is a direct child directory containing `state.json`, `artifacts/`, and a temporary `.state.lock` while mutating:

```bash
python3 scripts/goalflow.py task --workspace /path/to/project root
python3 scripts/goalflow.py task --task-root /safe/task-store init audit-docs \
  --title "Audit docs" --step inventory --step validate
python3 scripts/goalflow.py task --task-root /safe/task-store status
python3 scripts/goalflow.py task --task-root /safe/task-store doctor
```

States: `pending`, `running`, `blocked`, `done`, `failed`, `canceled`, `abandoned`. Mutations use an exclusive non-lease lock with atomic state replacement. Links, junctions, reparse points, artifact drift, orphan artifacts, stale heartbeats, held/malformed/unsafe locks, duplicate identities, resource-budget exhaustion, schema errors, and broken GoalFlow associations are reported or rejected.

Bind a task to an existing runtime graph at creation:

```bash
python3 scripts/goalflow.py --project-root /path/to/project task \
  --task-root /safe/task-store init implementation-a --title "Implement A" \
  --goal-id release --stage-id implementation --run-id worker-a
```

Legacy-v1 Goal bindings additionally require global `--compatibility-mode legacy-v1`.

### Task-root resolution order

1. explicit `--task-root`;
2. `GOALFLOW_TASK_ROOT`;
3. `GOALFLOW_HOME/tasks`;
4. an existing host store in the workspace (Codex only after bounded runtime-index and project-identity verification);
5. host default: Pi uses the Git root's `.pi-tasks`; a verified initialized Codex GoalFlow project uses `.codex-runtime/tasks`;
6. safe fallback: Git-root `.pi-tasks`, then `~/.pi-tasks` outside Git.

Use `--host pi|codex|auto` to make cross-host intent explicit. An explicit root is always portable across hosts. Non-migration commands require the directory name to equal `state.task_id`. Legacy normalization is dry-run by default; apply requires an explicit root, compares exact source bytes, preserves repaired source identity, and creates a durable sibling backup:

```bash
python3 scripts/goalflow.py task --task-root /path/to/copied-store migrate
python3 scripts/goalflow.py task --task-root /path/to/copied-store migrate --apply
```

## Goal/Stage/Run runtime

```bash
python3 scripts/goalflow.py --project-root /path/to/project init plan \
  --runtime-id project-flow > /tmp/goalflow-init.json
python3 scripts/goalflow.py --project-root /path/to/project init apply \
  --plan /tmp/goalflow-init.json --confirm-sha <plan_sha256>
```

The existing `.codex-runtime` format and commands remain compatible. `inspect`, `validate`, `list-goals`, and `recover` are bounded reads.

New Goals use assurance format 2 and the built-in `paper-review-v1` policy unless an explicit content-addressed custom policy is supplied. Required validation, immutable snapshots, advisory assessment, and final human self-attestation remain the success authority — a caller-written passed check or a completed task cannot bypass these gates. Treat every actor/separation label as `self_attested_unverified`, not authenticated identity. Rebuild and reassess after scoped drift; never carry approval forward.

Use `recover --goal-id <id>` after interruption. Recovery follows only `.codex-runtime/state.json` and its named immutable objects; it does not scan directories, select by timestamp, or resume a cross-session running Run.

## Evidence discipline

Observation, inference, and conclusion are different. Record commands, bounded output, hashes, or test reports as evidence artifacts. State exactly what an observation proves — a failed ping proves only that the ping attempt received no reply; a successful TCP/SSH handshake is not proof of application health or authorization. Mark unverified claims; do not turn missing evidence into a conclusion in either direction.

## Verification

Run all four before claiming a change is complete:

```bash
python3 -m compileall -q scripts tests
python3 -m unittest discover -s tests -v
python3 scripts/goalflow.py --help
python3 scripts/goalflow.py task --help
```

Pi package smoke tests should use `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`, `PI_OFFLINE=1`, and a temporary working directory, snapshot those config directories before/after, and exercise the registered tool through isolated RPC/provider plumbing. The extension uses Pi's official 50 KiB/2,000-line truncation helpers and does not impose a generic hard process timeout. Do not test against real Pi configuration or an active task store.

## Further reading

[architecture](docs/architecture.md) · [AI orchestration roadmap](docs/ai-orchestration-roadmap.md) · [task records](docs/task-records.md) · [task migration](docs/task-migration.md) · [Pi deployment](docs/pi.md) · [Pi templates](templates/pi/README.md) · [Codex deployment](docs/codex.md) · [runtime contract](skills/goalflow/references/contract.md) · [roles](skills/goalflow/references/roles.md) · [assurance](skills/goalflow/references/assurance.md) · [runtime layout](skills/goalflow/references/runtime-layout.md) · [migration boundary](skills/goalflow/references/migration.md)
