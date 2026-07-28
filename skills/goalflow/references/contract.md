# GoalFlow contract

The runtime may contain multiple Goals. Each Goal has append-only ordered Stages and immutable Run attempts. At most one nonterminal Stage per Goal is active or blocked. Feedback appends a successor Stage; retries create new Run IDs.

Run statuses are `prepared`, `running`, `awaiting_validation`, `succeeded`, `partial`, `blocked`, `failed`, `cancelled`, and `stale`. Writing Executors return `needs_review` after Level 1. A separate validator names the subject Run and records `accept`, `revise`, `reject`, or `blocked`. Only an accepted validation may promote implementation work. A Goal completes only after an accepted Validation Stage and a terminal Completed Stage.

Every mutation supplies the current runtime revision and exact applicable identity. Timestamps are evidence, never ordering authority. Unknown schema majors, stale revisions, identity drift, missing objects, unbounded records, path traversal, symlink escape, unexpected outputs, secret-like paths, lock mismatch, and self-validation fail closed.

The repository writer slot is global across Goals in v1. Its Goal/Stage/Run identity, sorted exact targets, target digest, and manifest digest must agree with the Run. Locks have no lease and are never stolen or deleted based on age.

Control records are bounded. A Run manifest defaults to 12 files and 256 KiB. A Run result is at most 16 KiB, with no transcripts, reasoning, raw logs, full diffs, or secrets.
