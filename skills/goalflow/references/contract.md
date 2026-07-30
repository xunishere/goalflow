# GoalFlow contract

The runtime may contain multiple Goals. Each Goal has append-only ordered Stages and immutable Run attempts. At most one nonterminal Stage per Goal is active or blocked. Every mutation supplies the current runtime revision; unknown schema, stale revision, identity/hash drift, path ambiguity, links/reparse points, unbounded records, secrets, and lock mismatch fail closed.

## Goal formats

`goal create` always produces `format_version: 2` with assurance, defaulting to the exact built-in `paper-review-v1` policy. Built-in profile content cannot be overridden. Custom definitions receive a content-addressed profile. Goals without `format_version`/`assurance` are `legacy-v1` compatibility objects. Creation requires `create-legacy --compatibility-confirm legacy-v1`; ordinary reads/mutations require global `--compatibility-mode legacy-v1`. `assurance-enable` and legacy `accept` are explicit compatibility entries. Terminal Goals are not upgraded, and legacy `accept` is rejected for format 2.

## Assurance contract

Validation, advisory assessment, and final human self-attestation are separate. Policy fields directly control required gates, acceptance of manual validation, assessor types and limitations, human role/separation claim, artifact inclusion, and full/targeted budgets. Required assessment with zero full budget and verified identity without a trusted provider are rejected as unsatisfiable.

A validation record binds exact Manifest/Result digests. `validation-run` executes direct bounded argv with no shell, timeout, executable hash, exit code, bounded output hashes, and exact file evidence. `validation-record` is marked self-attested and does not satisfy the default policy. Latest same-subject validation supersedes older validation.

`snapshot-create` derives the latest Run declaring each deliverable. It requires selected Runs to be succeeded and currently validated, then binds canonical Manifest/Result objects and securely observed manifest inputs, deliverables, configured Run artifacts, and configured Result claims. At least one delivery/file is required. Git metadata is intentionally absent and has no gate authority.

Assessment has advisory authority only. Findings and coverage are strict; accept cannot coexist with an open blocker/major. Full coverage equals all snapshot Runs/files. Targeted coverage equals the computed child delta and needs a currently accepted full parent. Policy-required limitations must be nonempty.

Approval has final workflow authority but assurance level `final_human_self_attestation`. The local CLI cannot authenticate actor type, actor ID, role, or separation; those fields are `self_attested_unverified`. A verified-identity policy fails closed until a trusted host provider exists.

Validation, assessment, and approval objects receive monotonic sequence and category-local `supersedes_sha256`. Completion uses only the latest same-snapshot/category state: later failure/self-attestation, revise/reject, or reject/revoke invalidates older positive state. Approval is never inherited by a successor snapshot.

Completion rebuilds and exactly compares Run and file scope, rehashes all named content-addressed objects, and rechecks evidence and current effective decisions. Input, output, claimed artifact, nested object, or relevant Run drift requires a new snapshot and decisions. Creating a successor with unchanged canonical content (all snapshot fields except lineage metadata) is rejected; changing only the parent cannot manufacture a new snapshot identity.

## Filesystem and bounds

Persisted scoped paths are already-normalized project-relative POSIX paths using `/` only and are bounded to 4096 characters; record/schema validation never rewrites `\\`. The direct `lock acquire --target` boundary may translate `\\` to `/` before validation, and only the POSIX spelling is stored. The shared structural schema rejects empty segments, `.`/`..`, escape/absolute paths, ADS colons, control characters, trailing slash/dot/space, and case-insensitive Windows device components (`CON`, `PRN`, `AUX`, `NUL`, `COM*`, `LPT*`, including extensions). A separate scoped-path security policy rejects secret/credential/token and private-key-like components; this content policy is explicitly CLI-only rather than being misrepresented as path structure in JSON Schema. Symlink/reparse components and case-fold aliases are also forbidden. Runtime authority paths are independently checked before initialization and every load/write: `.codex-runtime`, checkpoint, object store, and mutex/migration/artifact directories must be non-reparse components resolving under the project root. Directory fsync is best-effort only for explicit Windows unsupported-operation errors; all other `OSError` values propagate. Scoped files are at most 16 MiB each and snapshots at most 64 MiB; validation evidence is at most 32 MiB. Hashing uses one handle and verifies pre/post device/inode, size, and mtime. This is robust for a trusted single-user workflow but is not isolation against a malicious process with local write/admin access.

## Writer and records

The repository writer slot is global. Its Goal/Stage/Run identity and exact sorted targets must agree with the Manifest. Locks have no lease and are never stolen by age. Run Results are at most 16 KiB and must not contain transcripts, reasoning, raw logs, full diffs, or secrets. Their summary has at most five strings and at most 1200 characters in aggregate. The schema records this aggregate/byte rule as CLI-only because JSON Schema cannot express cross-array character totals or canonical encoded byte size; schema parity is claimed only for directly expressible constraints.

Homogeneous micro-fixes sharing one observable objective, one writer, one exact target set, and shared checks should remain one Executor Run until validation. This is orchestration guidance, not an extra persisted batch field: format 2 continues through validation, snapshot, assessment, and approval without weakening the strict Manifest/Run schemas.

`recover --compact` is capped at 16 KiB. It reports a single current Run only when the active state is unambiguous; multiple actionable Runs produce an explicit blocker, and terminal Goals return a host-neutral handoff capsule. Plain `recover` keeps the earlier response fields/action values. `outputs` is a separate paginated projection whose pages are capped at 32 KiB: assurance-v2 requires the current snapshot to satisfy its effective policy gates and returns only `project_deliverable` files, while legacy-v1 requires its explicit Validator acceptance. Page 0 returns a digest of the complete accepted view; later offsets must repeat it, and view changes fail closed. Neither compact view exposes artifact roots, logs, claimed evidence, or object-store paths.
