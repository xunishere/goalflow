# Runtime layout and authority

All GoalFlow-owned mutable project state stays below `.codex-runtime`:

```text
.codex-runtime/
  state.json
  objects/sha256/<digest>.json
  mutation.lock/owner.json
  plans/
  migration/
```

`state.json` is the only active checkpoint. Goal and lifecycle objects are canonical JSON and content-addressed. A mutation creates or verifies immutable objects first, then atomically replaces and fsyncs `state.json`. Objects that are not referenced by the committed checkpoint have no authority.

The mutation mutex is created exclusively and has no expiry. A malformed, mismatched, or pre-existing mutex blocks writes. Recovery follows checkpoint references only and never reconstructs truth by scanning object, artifact, archive, migration, or business directories.

Paths stored in manifests are normalized POSIX project-relative paths. Empty components, `.`, `..`, absolute paths, NUL bytes, and resolved escape from the project root are rejected. `.env`, `.apikey`, credential, token, and secret paths are forbidden.

Initialization is two phase. `init plan` is read-only and emits canonical proposed bytes and a SHA-256. `init apply` requires the exact saved plan and confirmation digest, refuses an existing runtime or symlink target, and publishes the runtime atomically.
