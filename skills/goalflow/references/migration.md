# Legacy migration boundary

GoalFlow v1 migrates only completed or explicitly quiesced legacy snapshots. The user must stop all legacy sessions and keep them stopped through cutover. GoalFlow performs two hash checks and fails closed on detected drift, but Codex cannot mechanically fence an unaware stale session.

The caller supplies a bounded plan naming the sole legacy checkpoint, its referenced active records, control and repository locks, routing files, known mutators, and any outputs that determine recovery. GoalFlow never discovers this set by repository scan. Unknown actors, running work, active or ambiguous locks, incomplete inventory, missing confirmation, and uncertain reads are refused.

One narrow presence guard is explicit: `plan/orchestration/state.json` is recognized as a legacy checkpoint. It blocks `init`; if `.codex-runtime` also exists, ordinary runtime use and Codex task-root discovery require an active or incident migration binding for that exact regular-file path and hash. Verification walks no-follow directory/file descriptors and checks one file handle before and after hashing; platforms without safe `dir_fd` traversal fail closed. This detects a second control plane but does not infer the caller's migration inventory.

`migrate attest-quiescence` creates canonical plan-bound JSON. It is an operational assertion, not a lease or proof. Any change in the bound set invalidates it. Completed snapshots also require attestation.

H1 is computed before staging. H2 recomputes the identical ordered path/size/hash set after replacement bytes are prepared. H2 drift aborts before publication. A stale write after H2 is the disclosed non-fenced window; post-publication binding checks create an incident block rather than accepting affected work.

Cutover is copy-only and tombstone-first: revoke the legacy checkpoint, update exact routing paths, then publish the validated GoalFlow runtime. There may be a safe interval with no writable authority; both planes must never be writable under the cooperative protocol. Normal recovery after cutover reads only the committed GoalFlow graph. Changed legacy records are provenance or drift evidence, never active inputs.

Rollback is allowed only from exact backups while the GoalFlow mutation count remains zero, with no writer or mutation mutex. GoalFlow is deactivated before legacy checkpoint restoration. Later reversal is a new audited migration.
