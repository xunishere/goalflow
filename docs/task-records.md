# GoalFlow recoverable task records

GoalFlow task records are the native execution history for bounded delegated work. They share the GoalFlow CLI and can be associated with a Goal, Stage, and Run; GoalFlow does not dispatch agents, install templates, or modify user configuration.

## Root resolution

The CLI resolves a task root in deterministic priority order:

1. `--task-root <path>`;
2. `$GOALFLOW_TASK_ROOT`;
3. `$GOALFLOW_HOME/tasks`;
4. an existing `.pi-tasks`, or `.codex-runtime/tasks` only when `.codex-runtime/state.json` is a bounded, non-link GoalFlow runtime index with the matching canonical project identity;
5. Pi: `<nearest-git-root>/.pi-tasks`; verified initialized Codex runtime: `<project>/.codex-runtime/tasks`;
6. safe fallback: Git-root `.pi-tasks`, then `~/.pi-tasks` outside Git.

A directory named `.codex-runtime` is never sufficient authority. Explicit `--host codex` safely falls back to the project's `.pi-tasks` (`codex-fallback-pi`) until runtime initialization succeeds; therefore task-first and runtime-first clean-project orders cannot poison `init plan/apply`. The selected source and both absolute roots are written to `workspace` in state. The main CLI defaults task workspace discovery to global `--project-root`. For automation, pass both `--workspace` and `--task-root` rather than relying on discovery. Dry-run migration may use discovery, but `migrate --apply` refuses unless `--task-root` is explicitly present.

The selected task root is canonicalized. Every task entry beneath it must be a normal direct child directory: symbolic links, Windows junctions, and other detected reparse points are rejected before `state.json` is read. Artifact components and `state.json` links are rejected as well.

This commit requires secure `os.open(..., dir_fd=...)` traversal plus `O_DIRECTORY`/`O_NOFOLLOW` for task-store reads and writes. Native CPython on Windows lacks that combination, so task operations that open a store fail closed with `platform lacks secure dir_fd path traversal for task-store I/O`; Git Bash does not change the Windows Python API. Use a validated POSIX Python/filesystem environment for task records. Even there, Python's standard library cannot make the workflow a security boundary against a malicious same-account actor that can replace filesystem entries concurrently; keep the task store writable only by trusted principals.

```bash
python scripts/goalflow.py task --workspace /path/to/repo root
python scripts/goalflow.py task --task-root /safe/task-store init docs-audit \
  --title "Audit documentation" --step "Inventory" --step "Validate links"
```

## Native GoalFlow association

`task init` accepts `--goal-id`, optional `--stage-id`, and optional `--run-id` together with global `--project-root`. The record stores the canonical project identity and runtime ID. GoalFlow validates this graph when initializing and in `status`/`doctor`; moving, replacing, or deleting a referenced runtime object produces a binding finding. Binding a legacy-v1 Goal is rejected by default and requires the global `--compatibility-mode legacy-v1` on initialization and every validation read.

The association is observational, not an acceptance bridge. Task mutations never mutate `.codex-runtime`: `done` does not write a Result or validation, and cannot advance Stage/Goal status. GoalFlow's existing Result, validation, assessment, snapshot, and approval checks remain authoritative.

## Lifecycle and checkpoints

Schema v2 is documented in `assets/task-state.schema.json`. The optional `goalflow` field was added compatibly, so existing schema-v2 records without it remain readable. Task statuses are:

- `pending`: registered but not started;
- `running`: actively progressing;
- `blocked`: waiting for a named external action; `blocker` is required;
- `failed`: the attempt encountered an execution failure and is terminal;
- `done`: the delegated task finished and `summary` is non-empty; this is not GoalFlow acceptance;
- `canceled`: intentionally stopped by the user/planner;
- `abandoned`: superseded or not intended to resume.

Steps and artifacts use fixed object shapes. Step transitions are `pending -> running|skipped|canceled`, `running -> blocked|done|failed|canceled`, and `blocked -> running|failed|canceled`; terminal steps cannot be rewritten or regressed. Task `done` requires every step to be `done`, `skipped`, or `canceled`. Pending steps have null timestamps, active steps have `started_at`, completed terminal steps have `completed_at`, and runtime validation enforces `created_at <= heartbeat_at <= updated_at` plus step/artifact/blocker/error timestamp ordering. `heartbeat_at` is liveness evidence, not ownership authority and not permission to steal a lock.

Task state is a recovery capsule, not a transcript. New CLI writes restrict titles and step names to 512 UTF-8 bytes, summaries to 1200 bytes, step notes and blocker/error action text to 600 bytes, and artifact descriptions to 512 bytes; all are single-line. Existing schema-v2 records remain readable under the older broad schema limits. Put detailed observations, copied text, command output, and historical explanation in an artifact, then keep only one current canonical statement in task state.

```bash
python scripts/goalflow.py task --task-root /safe/task-store step docs-audit Inventory --status running
python scripts/goalflow.py task --task-root /safe/task-store step docs-audit Inventory \
  --status done --note "12 files inventoried"
python scripts/goalflow.py task --task-root /safe/task-store heartbeat docs-audit
python scripts/goalflow.py task --task-root /safe/task-store update docs-audit \
  --status blocked --reason "reviewer decision missing" --next-action "planner selects policy"
python scripts/goalflow.py task --task-root /safe/task-store update docs-audit \
  --status running
python scripts/goalflow.py task --task-root /safe/task-store step docs-audit Validate-links --status running
python scripts/goalflow.py task --task-root /safe/task-store step docs-audit Validate-links --status done
python scripts/goalflow.py task --task-root /safe/task-store update docs-audit \
  --status done --summary "Links validated; two redirects documented"
```

Allowed task transitions are `pending -> running|canceled|abandoned`, `running -> blocked|done|failed|canceled|abandoned`, and `blocked -> running|failed|canceled|abandoned`. `done`, `failed`, `canceled`, and `abandoned` are immutable: heartbeat, step, artifact, and update commands reject them, including same-status rewrites. There is no reopen command; start a new task ID so history remains explicit.

Mutations take an exclusive per-task mkdir lock, write a same-directory temporary file, fsync where supported, and atomically replace `state.json`. Locks have no lease and are not stolen based on age. The CLI handles catchable termination signals by removing a lock only when `owner.json` still matches its own PID and random nonce. Forced process termination or a crash can leave a lock by design; no generic Pi hard timeout steals or deletes it.

## Evidence and artifacts

Keep bulky observations separate from the bounded conclusion. Artifact records are task-relative and must point below `artifacts/`.

```bash
python scripts/goalflow.py task --task-root /safe/task-store artifact docs-audit \
  artifacts/link-check.txt --kind evidence --description "Bounded link checker output"
```

Registration records size and SHA-256. A single registered artifact is limited to 64 MiB. `doctor` reports later drift. Never place credentials, tokens, private keys, database data, production logs, internal network details, or session exports in artifacts intended for version control. In normal use the entire task root is ignored and remains local.

An observation proves only its layer. No ICMP reply does not prove an address is unused, down, or unreachable by TCP. An open port does not prove application health or authorization. Record the probe and qualify the conclusion.

## Doctor and status

```bash
python scripts/goalflow.py task --task-root /safe/task-store status docs-audit --stale-after 3600
python scripts/goalflow.py task --task-root /safe/task-store doctor --stale-after 3600
```

Use exact-task `status` for routine parent recovery. Root-wide status and `doctor` can legitimately produce many findings; run them in a bounded diagnostic leaf when the result may be large, store full findings as an artifact, and return only counts, blocker codes, and the artifact reference to the parent.

`doctor` exits 1 when it finds stale running tasks, missing/invalid state, duplicate stored task IDs, schema problems, missing or drifted registered artifacts, unregistered files, resource-budget exhaustion, or I/O failures beneath `artifacts/`. It diagnoses a held lock with its bounded owner record and distinguishes malformed and unsafe lock paths. It is read-only and never deletes a lock.

A task being stale or its owner process being absent does not grant permission to delete its lock or resume it concurrently. Inspect the owner/process context and reconcile explicitly.

## Legacy migration

Migration handles common legacy drift: missing schema/timestamps/workspace/heartbeat, `steps` stored as an object, string artifact entries, spelling/status aliases, and unknown fields. Unknown data is retained in `extensions` when practical.

The default is a read-only preview:

```bash
python scripts/goalflow.py task --task-root /path/to/copied-fixture migrate
```

Apply only after reviewing the preview, preferably to a copied task store first:

```bash
python scripts/goalflow.py task --task-root /path/to/copied-fixture migrate --apply
```

Each applied state receives a sibling timestamped `state.json.bak-*` backup. Backup contents are flushed and fsynced before atomic state replacement; parent-directory fsync is best effort where supported (notably limited on some Windows filesystems). Under the lock, apply compares the exact original bytes, not parsed/canonical equivalence, so whitespace-only or key-order changes abort. Migration explicitly repairs `task_id` to the directory name and preserves the prior value in `extensions.migration_source.task_id`. Apply mode never uses environment, host, Git-root, or home discovery: the caller must pass `--task-root`. Dry-run output always identifies the resolved target root and resolution source. Migration never searches outside that root. Do not point examples or tests at an active real task store.

## Resource budgets

State JSON is limited to 256 KiB and parsed/serialized as strict standard JSON. Unpaired Unicode surrogates and non-standard or non-finite numbers (`NaN`, `Infinity`, `-Infinity`, including overflow such as `1e999`) are rejected at every depth, including `extensions`; valid escaped surrogate pairs are normalized to their Unicode scalar value. Validation, hashing, migration, and atomic rewrite all fail before replacement, while `status`/`doctor` return bounded structured diagnostics and `doctor` continues aggregating other task failures. Runtime validation also caps UTF-8 strings, 256 steps, 512 registered artifacts, 1,000 direct task directories, and recursive extension objects/arrays (64 members per container, depth 16, 2,048 nodes). Doctor traverses at most 5,000 artifact entries and 1,000 artifact directories and hashes at most 256 MiB per run. Exceeding a budget fails closed; doctor emits structured `resource_budget` or `resource_or_io` findings. `OSError`, `RecursionError`, malformed JSON, invalid Unicode/numbers, and unreadable paths are converted to bounded errors/findings rather than tracebacks.

## Host packages, plugins, and templates

The root `package.json` is the Pi package manifest and loads `extensions/goalflow.ts` plus the GoalFlow skill. `.codex-plugin/plugin.json` is the Codex plugin manifest and exposes the same skill through a separately configured marketplace/install flow. Neither host manifest initializes a project or proves that a running session/thread loaded the resource.

`templates/pi/` remains a set of optional, reviewable role-policy source files; it is not a second plugin or installer, is not declared by the Pi package manifest, and has no Codex deployment target. GoalFlow runtime does not modify Pi/Codex authentication, settings, sessions, context/agent files, marketplaces, or existing tasks. See the [Pi deployment guide](pi.md), [Pi template guide](../templates/pi/README.md), and [Codex deployment guide](codex.md).
