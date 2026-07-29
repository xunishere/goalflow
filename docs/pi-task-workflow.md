# Recoverable planner/subagent tasks

TaskFlow is an optional, standard-library companion to the GoalFlow Codex runtime. It provides hygiene for a planner that delegates bounded work to isolated subagents. It does not dispatch agents, install templates, or modify user configuration.

## Root resolution

The CLI resolves a task root in deterministic priority order:

1. `--task-root <path>`;
2. `$GOALFLOW_HOME/tasks`;
3. `<nearest-git-root>/.pi-tasks`, discovered from `--workspace` (or the process directory only as the discovery start point);
4. `~/.pi-tasks`.

The selected source and both absolute roots are written to `workspace` in state. For automation, pass both `--workspace` and `--task-root` rather than relying on discovery. Dry-run migration may use discovery, but `migrate --apply` refuses unless `--task-root` is explicitly present.

The selected task root is canonicalized. Every task entry beneath it must be a normal direct child directory: symbolic links, Windows junctions, and other detected reparse points are rejected before `state.json` is read. Artifact components and `state.json` links are rejected as well. This is fail-closed when filesystem metadata can be inspected. Python's standard library cannot provide a portable race-proof directory handle walk on every supported Windows/POSIX filesystem, so TaskFlow is not a security boundary against an attacker who can replace filesystem entries concurrently; keep the task store writable only by trusted principals.

```bash
python scripts/taskflow.py --workspace /path/to/repo root
python scripts/taskflow.py --task-root /safe/task-store init docs-audit \
  --title "Audit documentation" --step "Inventory" --step "Validate links"
```

## Lifecycle and checkpoints

Schema v2 is documented in `assets/task-state.schema.json`. Task statuses are:

- `pending`: registered but not started;
- `running`: actively progressing;
- `blocked`: waiting for a named external action; `blocker` is required;
- `failed`: the attempt encountered an execution failure and is terminal;
- `done`: acceptance checks passed and `summary` is non-empty;
- `canceled`: intentionally stopped by the user/planner;
- `abandoned`: superseded or not intended to resume.

Steps and artifacts use fixed object shapes. `heartbeat_at` is liveness evidence, not ownership authority and not permission to steal a lock.

```bash
python scripts/taskflow.py --task-root /safe/task-store step docs-audit Inventory \
  --status done --note "12 files inventoried"
python scripts/taskflow.py --task-root /safe/task-store heartbeat docs-audit
python scripts/taskflow.py --task-root /safe/task-store update docs-audit \
  --status blocked --reason "reviewer decision missing" --next-action "planner selects policy"
python scripts/taskflow.py --task-root /safe/task-store update docs-audit \
  --status running
python scripts/taskflow.py --task-root /safe/task-store update docs-audit \
  --status done --summary "Links validated; two redirects documented"
```

Allowed task transitions are `pending -> running|canceled|abandoned`, `running -> blocked|done|failed|canceled|abandoned`, and `blocked -> running|failed|canceled|abandoned`. `done`, `failed`, `canceled`, and `abandoned` are immutable: heartbeat, step, artifact, and update commands reject them, including same-status rewrites. There is no reopen command; start a new task ID so history remains explicit.

Mutations take an exclusive per-task mkdir lock, write a same-directory temporary file, fsync where supported, and atomically replace `state.json`. Locks have no lease and are not stolen based on age.

## Evidence and artifacts

Keep bulky observations separate from the bounded conclusion. Artifact records are task-relative and must point below `artifacts/`.

```bash
python scripts/taskflow.py --task-root /safe/task-store artifact docs-audit \
  artifacts/link-check.txt --kind evidence --description "Bounded link checker output"
```

Registration records size and SHA-256. `doctor` reports later drift. Never place credentials, tokens, private keys, database data, production logs, internal network details, or session exports in artifacts intended for version control. In normal use the entire task root is ignored and remains local.

An observation proves only its layer. No ICMP reply does not prove an address is unused, down, or unreachable by TCP. An open port does not prove application health or authorization. Record the probe and qualify the conclusion.

## Doctor and status

```bash
python scripts/taskflow.py --task-root /safe/task-store status --stale-after 3600
python scripts/taskflow.py --task-root /safe/task-store doctor --stale-after 3600
```

`doctor` exits 1 when it finds stale running tasks, missing/invalid state, duplicate stored task IDs, schema problems, missing or drifted registered artifacts, or unregistered files beneath `artifacts/`. It is read-only.

A task being stale does not grant permission to delete its lock or resume it concurrently. Inspect the owner/process context and reconcile explicitly.

## Legacy migration

Migration handles common legacy drift: missing schema/timestamps/workspace/heartbeat, `steps` stored as an object, string artifact entries, spelling/status aliases, and unknown fields. Unknown data is retained in `extensions` when practical.

The default is a read-only preview:

```bash
python scripts/taskflow.py --task-root /path/to/copied-fixture migrate
```

Apply only after reviewing the preview, preferably to a copied task store first:

```bash
python scripts/taskflow.py --task-root /path/to/copied-fixture migrate --apply
```

Each applied state receives a sibling timestamped `state.json.bak-*` backup. Backup contents are flushed and fsynced before atomic state replacement; parent-directory fsync is best effort where supported (notably limited on some Windows filesystems). Apply mode never uses `$GOALFLOW_HOME`, Git-root, or home fallback: the caller must pass `--task-root`. Dry-run output always identifies the resolved target root and resolution source. Migration never searches outside that root. Do not point examples or tests at an active real task store.

## Pi templates

`templates/pi/` contains reviewable examples for planner instructions and executor/scout/remote-ops agents. Copy them manually only after reviewing them against the installed Pi version and local policy. The repository does not install or modify `~/.pi`, authentication, settings, sessions, or existing tasks.
