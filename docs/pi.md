# Using GoalFlow with Pi

GoalFlow follows Pi's documented package mechanism. The root `package.json` declares:

- `extensions/goalflow.ts` as the extension;
- `skills/` as the skill resource directory.

Pi can trial the package without installation:

```bash
PI_OFFLINE=1 pi -e /path/to/goalflow
```

Or install it from a reviewed Git source:

```bash
pi install git:github.com/xunishere/goalflow
```

Pi packages and project-local resources execute with user permissions and are subject to project trust. Review the package before enabling it. GoalFlow has no install script and does not write Pi settings or credentials.

## Entry points

- `/skill:goalflow` loads the GoalFlow workflow instructions.
- `/goalflow <arguments>` invokes the shared CLI from the current project (simple whitespace-delimited arguments).
- `goalflow_task` is a structured extension tool. Its `arguments` array contains argv tokens after `goalflow task`.
- Direct shell use remains available: `python3 <package>/scripts/goalflow.py ...`.

The extension resolves its package root from `import.meta.url` and uses `pi.exec()` with an argv array, not a shell command. Set `GOALFLOW_PYTHON` when the appropriate Python executable is not named `python3` (`python` is the Windows default). It passes Pi's `AbortSignal` but does not impose the previous unsafe generic 30-second hard timeout. Catchable CLI termination removes only the process's own nonce-matched lock; forced termination remains visible to `doctor`.

The `goalflow_task` tool follows Pi's official output contract: `truncateHead` is used for successful JSON and `truncateTail` for errors. Its model-facing GoalFlow control projection is capped at 8 KiB or 200 lines; truncated output carries an explicit count/size notice and a temporary full-output path. The human-facing `/goalflow` notification retains Pi's default limits and states when truncated.

## Pi task recovery

With `PI_CODING_AGENT=true`, auto mode selects the nearest Git root's `.pi-tasks` unless an explicit/environment root or an existing verified host store takes precedence. A mere `.codex-runtime` directory is ignored; only a bounded state index with matching project identity authorizes `.codex-runtime/tasks`. Each delegation still receives an independent state file:

```bash
python3 scripts/goalflow.py task init inspect-api \
  --title "Inspect API" --step inventory --step verify
python3 scripts/goalflow.py task status inspect-api
python3 scripts/goalflow.py task doctor
```

For cross-host or automated work, pass `--task-root`. GoalFlow records workspace and resolution source in state. Task completion requires every declared step to be closed (`done`, `skipped`, or `canceled`). Large evidence remains under the task's `artifacts/` directory.

## Isolated validation

Never test package loading against real Pi configuration. Use temporary directories and offline mode:

```bash
PI_CODING_AGENT_DIR=/tmp/goalflow-pi-agent \
PI_CODING_AGENT_SESSION_DIR=/tmp/goalflow-pi-sessions \
PI_OFFLINE=1 \
pi --no-session --no-context-files --no-skills --no-extensions \
  -e /path/to/goalflow/extensions/goalflow.ts --list-models
```

The command may list no authenticated models; package loading succeeds when Pi reports no extension diagnostics and exits normally. Remove the temporary directories after the check.
