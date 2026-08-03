# Planner + subagent workflow

## Roles

- All user-requested tasks follow the role-based division of labor by default: the main conversation is the planner (define scope, split work, review evidence, and communicate decisions).
- Delegate command execution, bulk parsing, environment changes, and multi-file edits to an `executor`.
- Delegate bounded read-only discovery to a `scout`.
- Small scope is not a reason to run discovery or edits directly in the main context.
- Give every recoverable delegation a unique `task_id` and an explicit workspace.

## Task-root resolution

Do not assume that the process working directory is the task root. Resolve it in this order:

1. explicit `--task-root` / task-root supplied by the planner;
2. `$GOALFLOW_TASK_ROOT`;
3. `$GOALFLOW_HOME/tasks`;
4. an existing host store;
5. Pi `<nearest git root>/.pi-tasks`, otherwise the documented Codex/compatibility fallback.

Record the selected workspace root, task root, and resolution source in `state.json`. Reject task-directory and artifact-path symlinks, Windows junctions, or other reparse points beneath the canonical task root. Inspect the selected root with:

```bash
python scripts/goalflow.py task --workspace <workspace> root
```

## Delegation and recovery

- Use a collision-resistant task ID (`topic-purpose`, with a suffix when already present).
- Initialize before execution and update the current step after every meaningful checkpoint; close every declared step as `done`, `skipped`, or `canceled` before task `done`, and never regress a terminal step.
- Refresh `heartbeat_at` during long operations.
- Treat `blocked` as a first-class state: record the observed blocker and one concrete next action. Do not mislabel blocked work as failed or done.
- On restart, run `status`/`doctor`, read the named task state, verify the workspace identity, and continue only the first unfinished or blocked step.
- Never mutate or silently reuse a terminal task (`done`, `failed`, `canceled`, or `abandoned`). Create a new task ID for a new attempt; GoalFlow task records intentionally has no reopen operation.
- The planner tracks only concise conclusions and task paths. Large evidence stays under the task's `artifacts/` directory.

## Evidence discipline

Observation, inference, and conclusion are different:

- Record commands, bounded output, hashes, or test reports as evidence artifacts.
- State exactly what an observation proves. A failed ping proves only that the ping attempt received no reply; it does not prove that an address or service is unusable.
- A successful TCP/SSH handshake is not proof of application health or authorization.
- Mark unverified claims and assumptions. Do not turn missing evidence into a positive or negative conclusion.

## Safety

Never put credentials, private keys, tokens, session exports, database dumps, raw production logs, internal addresses, or real task directories in the repository. Project-local agent templates are repository-controlled code: review them before enabling project agent scope.
