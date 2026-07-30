# Task-record migration and compatibility

This document concerns delegated task records. Legacy GoalFlow control-plane migration remains documented in `skills/goalflow/references/migration.md` and is unchanged.

## Existing schema-v2 stores

GoalFlow reads the existing standalone schema-v2 layout in place: `<task-root>/<task-id>/state.json` and `artifacts/`. The added `goalflow` association is optional, so a valid v2 record does not need rewriting and no data is moved between `.pi-tasks` and `.codex-runtime/tasks`.

Choose the old store explicitly to continue it from either host:

```bash
python3 scripts/goalflow.py task --task-root /existing/.pi-tasks status
python3 scripts/goalflow.py task --task-root /existing/.pi-tasks doctor
```

There is no public compatibility CLI under the old product name. The supported entry is `goalflow task ...`.

## Older or drifted records

`goalflow task migrate` normalizes common pre-v2/drifted forms: absent timestamps/workspace, status spelling aliases, object-shaped steps, string artifacts, and unknown fields. Unknown data is retained in `extensions` where practical.

Preview is read-only and may use discovery:

```bash
python3 scripts/goalflow.py task --task-root /copied/store migrate
```

Apply requires a non-empty explicit `--task-root`:

```bash
python3 scripts/goalflow.py task --task-root /copied/store migrate --apply
```

For every changed state, GoalFlow writes and fsyncs a sibling `state.json.bak-<timestamp>` before atomically replacing `state.json`. It rechecks the exact raw state bytes under the per-task lock and aborts even for parsed-equivalent whitespace or key-order changes. Migration is the only command allowed to repair a directory/state identity mismatch: it sets `task_id` to the directory name and preserves the old value under `extensions.migration_source.task_id`. Migration is bounded to direct task children of the selected root and fails closed on links, junctions, reparse points, unsafe artifacts, or resource limits.

## Host-root changes

Do not implicitly move records merely to adopt a different host convention. Either keep using the old root explicitly, or copy the entire inactive root after review and run `doctor` against the copy. Never merge active roots by timestamp, and never run migration tests against a live user store.

## GoalFlow runtime compatibility

Task integration does not rewrite `.codex-runtime/state.json`, immutable objects, assurance records, or legacy Goal formats. Existing GoalFlow runtimes continue using their current explicit compatibility/migration rules. A legacy-v1 Goal task binding requires global `--compatibility-mode legacy-v1`; the task layer does not silently enable compatibility. Adding a task binding records references in the task only; it does not back-write the runtime graph.

Frozen compatibility fixtures and their repository-history provenance are recorded in `tests/fixtures/SOURCES.md`.
