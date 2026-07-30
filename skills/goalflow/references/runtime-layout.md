# Runtime layout and authority

All GoalFlow-owned mutable state stays below `.codex-runtime`:

```text
.codex-runtime/
  state.json
  objects/sha256/<digest>.json
  mutation.lock/owner.json
  migration/
```

`state.json` is the only active checkpoint. Referenced Goal, Manifest, Result, snapshot, validation, assessment, and approval JSON objects are canonical and content-addressed. Publication writes immutable objects first and atomically replaces the checkpoint last. Unreferenced objects have no authority. Full validation follows references only and rehashes every nested object.

Format 2 snapshots bind exact selected Run/Manifest/Result digests and securely observed manifest inputs, deliverables, configured Run artifacts, and configured Result claims. Reverify regenerates both Run and file arrays and requires exact equality. Snapshot content is compared without `supersedes_snapshot_sha256` before publishing a successor, so lineage metadata alone cannot create a new identity; unchanged Run/file/object scope is rejected. Git HEAD/tree/index/dirty/untracked state is not stored or claimed as authoritative metadata; only explicit scoped paths gate completion.

Before initialization publication and before every runtime read/write, GoalFlow walks `.codex-runtime`, `state.json`, `objects/sha256`, and any mutex/migration/artifact directories with `lstat`. Symlinks, Windows junctions/other reparse points, nonconforming file types, or a resolved component outside the canonical project root fail closed. A pre-existing aliased runtime is never followed.

Persisted file paths use normalized POSIX `/` spelling; record/schema structure rejects backslashes, empty/dot/parent segments, path escape, Windows ADS/device names (including extensions), and tail-dot-space ambiguity. Direct CLI writer-target input may normalize `\\` at the argument boundary before storing only `/`. Scoped file reads additionally apply a distinct security policy rejecting secret/credential/token and private-key-like components, then walk every component and reject symlink/reparse paths and case aliases. A single open handle is hashed and checked with pre/post identity, size, and mtime. Per-file and aggregate byte limits apply. These controls detect normal drift and common TOCTOU signals but cannot isolate the process from a malicious local administrator/writer.

Directory fsync errors propagate except for the narrow Windows errors identifying unsupported directory open/fsync operations; those cases remain best-effort. The mutation mutex has no expiry. A malformed, mismatched, or existing mutex blocks writes. Recovery never reconstructs authority by scanning object, artifact, migration, or business directories.

Initialization is two phase. `init plan` emits canonical proposed bytes and a SHA-256. `init apply` requires the saved plan and confirmation digest, refuses an existing runtime/symlink target, and publishes atomically.

The runtime keeps three planes distinct:

1. Active authority is `state.json` plus exactly the immutable objects it names.
2. Accepted human-facing output is the byte-bounded, paginated `outputs` projection of policy-accepted project deliverables.
3. Archived evidence is the retained Run, artifact, and historical object data available only through explicit audit references.

`plan/orchestration/state.json` is a recognized legacy authority. Its presence blocks initialization. Alongside `.codex-runtime`, it is allowed only when the active/incident migration binding names that exact path and its current hash; missing binding, drift, symlink/reparse aliases, or unsafe file types fail closed. Codex task-store discovery performs the same authority check before trusting `.codex-runtime/tasks`.
