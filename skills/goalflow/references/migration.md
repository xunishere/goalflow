# Legacy migration boundary

GoalFlow v1 migrates only completed or explicitly quiesced legacy snapshots. The user must stop all legacy sessions and keep them stopped through cutover. GoalFlow detects bound drift and fails closed, but Codex cannot mechanically fence an unaware stale session.

The caller supplies a bounded plan naming the sole legacy checkpoint, its referenced active records, control and repository locks, routing files, known mutators, and any outputs that determine recovery. GoalFlow never discovers this set by repository scan. Unknown actors, running work, active or ambiguous locks, incomplete inventory, missing confirmation, and uncertain reads are refused. The checkpoint and every routing target must be members of the H1 snapshot, and paths must be unique without case aliases.

One narrow presence guard is explicit: `plan/orchestration/state.json` is recognized as a legacy checkpoint. It blocks `init`; if `.codex-runtime` also exists, ordinary runtime use and Codex task-root discovery require an active or incident migration binding for that exact regular-file path and hash. Verification walks no-follow directory and file descriptors, rejects links/reparse points and case aliases, and checks one file handle before and after reading. Platforms without safe descriptor traversal fail closed. This detects a second control plane but does not infer the caller's migration inventory.

`migrate attest-quiescence` creates canonical plan-bound JSON. It is an operational assertion, not a lease or proof. Any content change in the bounded set invalidates it. Completed snapshots also require attestation.

H1 records each source's path, byte count, SHA-256, device, inode, and nanosecond mtime from one descriptor-bound read. Its plan digest binds the ordered path/size/hash set, while the staged import manifest retains the identity fields for same-attempt drift detection. Staging securely reopens each source, requires the full observation to equal H1, writes only those bytes, and reopens every destination to verify its size and hash. `validate` and `cutover` repeat staged-copy verification; they reject source identity, hash, size, or mtime drift, including replace-and-restore races.

Before H2, cutover validates every routing `before_sha256`, constructs all replacement bytes, writes the final active migration binding into the candidate runtime, and durably writes a cutover journal. H2 then repeats the full ordered observation and must equal the import manifest, not merely the content digest. Nothing authoritative is changed before H2 succeeds.

After H2, cutover follows these journaled barriers:

1. Publish the exact prepared routing bytes while the original checkpoint remains the sole legacy authority.
2. Replace the checkpoint with the exact prepared tombstone.
3. Atomically rename the candidate runtime, validate its layout and authority binding, and fsync the project root.

Before durable runtime publication, any ordinary exception restores the exact H1 checkpoint and routing bytes from verified staged backups, verifies the restored hashes, refreshes only the restored file identities in the import manifest, resets the candidate state, and marks the journal rolled back. A later retry can proceed from that recovered legacy authority. A process restart encountering an interrupted journal performs the same recovery before observing a new H1. If failure is reported only after the root fsync, the GoalFlow authority remains committed and a retry recognizes the matching active migration idempotently. These paths never leave both legacy and GoalFlow writable; at every returned failure there is either the restored hash-matching legacy authority or the validated, durably published GoalFlow authority.

The known stale-write window after H2 remains an explicit cooperative-protocol limitation. Post-publication binding drift creates an incident block rather than accepting affected work. Normal recovery after successful cutover reads only the committed GoalFlow graph; staged legacy bytes remain provenance/recovery evidence and never become a second control plane.

User-requested rollback remains separate from automatic interrupted-cutover recovery. It requires exact separately authorized restore targets, zero GoalFlow mutations, no writer slot, and no mutation mutex. GoalFlow must be deactivated before restoring a legacy checkpoint. Later reversal is a new audited migration; this implementation does not authorize or perform a real project cutover by itself.
