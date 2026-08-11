# GoalFlow migration plan

## Release status

No real project migration was authorized or executed by this release Run. No legacy history, `plan/orchestration` state, active GoalFlow runtime, installed plugin, marketplace, or project control plane was modified.

## Preconditions for a separately authorized migration

1. Name the exact legacy authority roots, files, expected schema versions, and byte/SHA-256 inventory. Reject unknown records, aliases, links, reparse points, special files, or secret-bearing paths.
2. Obtain explicit owner authority for the exact project and cutover scope. Separate dry-run/preflight authority from real apply authority.
3. Establish quiescence: no running executor, active writer/mutation lock, ambiguous lock owner, unknown process, or uncoordinated writer. GoalFlow detects races but does not fence a stale external writer.
4. Capture H1 using secure no-follow reads bound to path, bytes, SHA-256, device, inode, size, and `mtime_ns`. Create and durably flush exact backups before authority changes.
5. Validate the staged GoalFlow v2 objects, checkpoint, assurance profile, identities, revisions, target sets, and content-addressed references without rewriting legacy history.
6. Obtain the required human confirmation immediately before apply.

## Controlled cutover

1. Prepare the durable journal and replacements before H2.
2. Reobserve every source at H2 and require exact equality with H1, including content and file identity observations. Any drift, new runner, lock, alias, or ambiguity blocks cutover.
3. Apply tombstone-first, copy-only publication through the accepted migration command and its exact bounded plan. Never make both control planes writable.
4. Fsync written files and containing directories, validate the published GoalFlow authority, then record the single authoritative checkpoint.
5. Treat any stale writer after H2 as an incident; do not claim this procedure provides kernel-level fencing.

## Failure and rollback

- Before durable publication, restore the exact H1 bytes and identity-bound legacy authority from the durable backup, verify it, and leave no writable GoalFlow authority.
- After durable publication, retain the validated GoalFlow authority and use the accepted idempotent recovery/retry path; do not reactivate legacy state merely because a command reported late failure.
- A later rollback requires separate authorization and an exact restore plan. It must re-establish quiescence, bind current authority and backup hashes, avoid dual writers, and preserve post-cutover history rather than silently discarding it.

## Human confirmation points

Explicit approval is required for: the source inventory, quiescence evidence, real apply, any incident decision after H2, and any rollback. This document is a plan, not migration authorization.
