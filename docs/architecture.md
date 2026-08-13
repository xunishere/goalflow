# GoalFlow architecture

GoalFlow has one product surface and one core CLI: `scripts/goalflow.py`.

## Core layers

- `scripts/goalflow.py`: public `goalflow` command, Goal/Stage/Run runtime, acceptance/assurance authority, and a pure proposal layer for capacity-aware routing.
- `scripts/goalflow_tasks.py`: internal task-record module used only through `goalflow task ...` and the Pi extension. It is not a separately published CLI or plugin.
- `.codex-runtime`: existing project-local Goal/Stage/Run checkpoint and immutable objects. Its format is not moved for Pi.
- task store: one directory per delegated task, each with its own `state.json`, `artifacts/`, and mutation lock.
- `skills/goalflow`: shared host instructions.
- `.codex-plugin/plugin.json`: Codex host entry.
- `package.json` + `extensions/goalflow.ts`: Pi package/extension entry.

## Association and authority

A task may bind to a runtime, Goal, Stage, and Run using canonical project identity plus IDs. The binding is validated against GoalFlow's content-addressed graph. Task state is execution history and recovery metadata, not acceptance authority.

Only the existing runtime commands can publish a Run Result, validation record, snapshot, assessment, approval, Stage transition, or Goal completion. Therefore a task can be done while its Run remains awaiting validation or its Goal remains draft/active.

## Storage and host policy

Pi convention is `.pi-tasks`; initialized Codex GoalFlow convention is `.codex-runtime/tasks`. The Codex root is eligible only after bounded runtime-index and canonical project-identity verification. Explicit Codex host selection safely falls back to project `.pi-tasks` before initialization, so task-first execution cannot create `.codex-runtime` or block two-phase runtime initialization. `--task-root` makes the same store usable from either host, and `--host pi|codex|auto` controls default discovery. `GOALFLOW_TASK_ROOT` and `GOALFLOW_HOME/tasks` are host-neutral overrides.

Task roots are independent of `.codex-runtime/state.json`; old GoalFlow projects continue unchanged. A verified Codex project gains a `tasks/` child only when task commands select that root. Pi does not require moving the Goal/Stage/Run runtime. Runtime authority files remain byte-identical across task lifecycle mutations.

## Routing boundary

The `route` command is a pure proposal layer between a host-observed capacity snapshot and a deterministic candidate decision. It does not discover telemetry, reserve capacity, mutate candidate health, queue work, schedule execution, create an agent, or dispatch a Run. The host supplies trusted state, performs a fresh admission check, and launches only the selected host-native candidate. See [capacity-aware load routing](load-routing.md).

## Safety model

Both layers use bounded JSON, atomic replacement, explicit non-lease locks, and fail-closed link/reparse checks. Task state additionally bounds strings, arrays, recursive extensions, direct task enumeration, artifact traversal, and doctor hashing. Task artifacts are content hashed and diagnosed for drift. Catchable termination cleans only a PID/nonce-owned lock; crash locks are retained and `doctor` reports held/malformed/unsafe locks and owner data without automatic deletion. The Pi model-facing tool uses Pi's truncation helpers with an 8 KiB/200-line GoalFlow control projection, saves truncated full output separately, and imposes no generic forced timeout.

Non-migration commands require directory name and `state.task_id` equality. Migration uses exact-byte concurrency guards and is the explicit repair path. Task/step transitions are closed and timestamp ordered; task `done` requires all steps in allowed completion terminals. Python's portable filesystem APIs cannot make directory traversal race-proof against a malicious same-account writer; task/runtime stores must be writable only by trusted principals. Directory fsync is best effort on filesystems that do not support it.
