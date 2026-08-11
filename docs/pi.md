# Using GoalFlow with Pi

GoalFlow has three separate Pi-facing layers. Treating them as one installer is unsafe and makes verification ambiguous.

| Layer | Source in this repository | How it becomes active |
| --- | --- | --- |
| Managed GoalFlow package runtime | Root [`package.json`](../package.json), [`extensions/goalflow.ts`](../extensions/goalflow.ts), and [`skills/goalflow/`](../skills/goalflow/) | `pi install`, a temporary `pi -e`, or an explicit local package entry; Pi loads the declared extension and skill |
| Optional planner/subagent workflow templates | [`templates/pi/`](../templates/pi/) | A user reviews, merges, and copies selected files to the documented user or project targets |
| Pi's subagent extension | Pi's official `examples/extensions/subagent/`, **not this repository** | Install the reviewed Pi example extension separately, then reload/restart Pi |

`pi install` manages only the first row. It does not copy `templates/pi/`, install custom agents, install Pi's subagent extension, or write `~/.pi/agent/AGENTS.md`. Source present in a clone is not the same as a template deployed to a target, and either of those is not proof that a running Pi session loaded it.

The package and update commands below were checked against Pi 0.84.1. On another Pi version, confirm them with `pi <command> --help` before changing settings.

## Prerequisites

- Pi with package support. On native Windows, Pi also requires a Bash implementation; Pi documents Git Bash as sufficient for Pi itself. Git Bash does not add the secure Python descriptor APIs that GoalFlow task-store I/O requires; see [Platform and task-store limitations](#platform-and-task-store-limitations).
- Python 3.11 or newer. GoalFlow uses `datetime.UTC` and has no third-party Python runtime dependency.
- Git for a Git-backed install.
- A reviewed GoalFlow source/ref and a trusted project when project-local resources will be enabled.

The Pi extension chooses `python` on Windows and `python3` elsewhere unless `GOALFLOW_PYTHON` names another interpreter. Direct CLI examples below use `<python-3.11>` as a cross-platform placeholder; substitute a verified executable such as `python3`, `python3.13`, `python`, or `py -3.12` as appropriate.

## Trust and execution boundary

Pi packages run with the permissions of the user who launched Pi. The GoalFlow extension can execute the bundled Python CLI, and the GoalFlow skill can instruct the model to use tools. Pi project trust is an input-loading guard, not a sandbox. Review at least `package.json`, `extensions/goalflow.ts`, `skills/goalflow/SKILL.md`, and the referenced skill documents before enabling the package.

The current GoalFlow package:

- declares one extension and the `skills/` resource directory;
- declares no npm lifecycle scripts and no third-party JavaScript runtime dependencies;
- registers `/goalflow` and the `goalflow_task` tool;
- does not install a daemon, hook, MCP server, dispatcher, scheduler, or custom agent;
- does not write Pi settings, credentials, sessions, trust decisions, context files, or templates by itself.

Pi's own `pi install` command does write a package source to settings. A user-scoped install writes `~/.pi/agent/settings.json`; `-l` writes `<project-root>/.pi/settings.json`. A trusted project may install a missing project package on startup. That host-managed behavior is distinct from GoalFlow runtime behavior.

There is no license file in the current repository. Confirm that your policy permits review and use before installation.

## Install or load the managed package runtime

### Temporary reviewed trial

A temporary trial does not add the package to settings:

```bash
PI_OFFLINE=1 pi -e <absolute-path-to-goalflow>
```

`-e` is appropriate for a quick test. The source directory remains operator-managed, and a new Pi process or a reload is needed after source changes.

### Managed Git install

User scope:

```bash
pi install git:github.com/xunishere/goalflow
```

Project scope:

```bash
pi install git:github.com/xunishere/goalflow -l
```

The unqualified Git source follows the repository's default ref when packages are updated. Use it only when that moving-source policy is intended.

For reproducibility, install a reviewed tag or exact commit. Do not replace `<reviewed-tag>` with a tag that has not been checked to exist and resolve to the intended commit.

```bash
pi install git:github.com/xunishere/goalflow@<reviewed-tag>
pi install git:github.com/xunishere/goalflow@8852d1105fdeeefb6ca540f27d3af1a3d0be1eac
```

Add `-l` to either command for project scope. An exact commit is the strongest Git identity in these examples. Record the source string and resolved commit with deployment evidence.

Pi stores managed Git checkouts below its user or project package area. When reconciliation changes a managed checkout, Pi resets and cleans that checkout before installing package dependencies. Do not develop in or keep uncommitted files inside a Pi-managed clone.

### Local development source

A local path is recorded without being copied:

```bash
pi install <absolute-path-to-goalflow>
pi install <absolute-path-to-goalflow> -l
```

Use an absolute path when the settings file may move or be shared. Relative paths are resolved relative to the settings file in which they appear. A local-path install tracks whatever is at that path on the next load; `pi update` is not a source-control or backup mechanism for that working tree.

For one-process isolation without writing settings, prefer `pi -e <absolute-path-to-goalflow>`.

## Activation and evidence

Installation, enablement, and loading are separate states:

1. **Source exists:** the reviewed checkout contains the manifest, extension, skill, and Python core.
2. **Package is configured:** `pi list` reports the expected source in user or project settings.
3. **Resources are enabled:** `pi config` (or `pi config -l`) shows the GoalFlow extension and skill enabled rather than filtered out.
4. **Project resources are trusted:** project settings and project extensions are not silently skipped by Pi's trust policy.
5. **Runtime is loaded:** a fresh or reloaded Pi session has no GoalFlow extension diagnostic, `/goalflow` is registered, and the GoalFlow skill is discoverable.
6. **Core can execute:** `/goalflow --help` or a direct CLI help command exits successfully with the intended Python interpreter; on a supported POSIX filesystem/runtime, a bounded `goalflow_task` operation also succeeds.

Useful checks are:

```bash
pi list
pi config                 # user settings; Tab can switch scope
pi config -l              # start in project overrides
<python-3.11> <goalflow-root>/scripts/goalflow.py --help
<python-3.11> <goalflow-root>/scripts/goalflow.py task --help
```

In an interactive session, use `/reload` after an install, enable/disable change, local source edit, or context/template deployment. `/reload` reloads extensions, skills, prompt templates, themes, keybindings, and context files. Restarting Pi is the clean fallback. If skill commands are enabled, `/skill:goalflow` proves that the skill command was discovered; `/goalflow --help` separately exercises the extension command. Neither `pi list` nor a source file on disk alone proves both resources are loaded.

### Isolated package smoke check

Do not point a smoke test at real Pi configuration or an active task store. Set the following variables to newly created temporary directories and remove them after the test:

```bash
PI_CODING_AGENT_DIR=<temporary-agent-dir> \
PI_CODING_AGENT_SESSION_DIR=<temporary-session-dir> \
PI_OFFLINE=1 \
pi --no-session --no-context-files \
  -e <absolute-path-to-goalflow> --list-models
```

Set environment variables with the equivalent syntax for the current shell. The command may list no authenticated models. For this startup-only check, success means the process exits normally and reports no package, skill, or extension diagnostic; it does not prove an authenticated model call or a task mutation.

To isolate only the extension entry point, use:

```bash
PI_CODING_AGENT_DIR=<temporary-agent-dir> \
PI_CODING_AGENT_SESSION_DIR=<temporary-session-dir> \
PI_OFFLINE=1 \
pi --no-session --no-context-files --no-skills --no-extensions \
  -e <absolute-path-to-goalflow>/extensions/goalflow.ts --list-models
```

That second check does **not** prove the package-declared skill loaded.

## What the managed runtime exposes

- `/skill:goalflow` loads the shared GoalFlow workflow instructions when Pi skill commands are enabled.
- `/goalflow <arguments>` invokes the shared CLI from the current project. Its arguments are split on whitespace, so use the structured tool or direct CLI for arguments requiring exact token control.
- `goalflow_task` is a structured extension tool. Its `arguments` array contains argv tokens after `goalflow task`.
- Direct shell use remains available through `<python-3.11> <package-root>/scripts/goalflow.py ...`.

The extension resolves its package root from `import.meta.url` and calls `pi.exec()` with an argv array, not a shell command. It passes Pi's `AbortSignal` but does not impose a generic hard timeout. Catchable CLI termination removes only the process's own nonce-matched lock; forced termination can leave a lock for `doctor` to report.

The `goalflow_task` tool uses Pi's truncation helpers. Successful output keeps the head and errors keep the tail; the model-facing GoalFlow projection is capped at 8 KiB or 200 lines. A truncated result reports counts and a temporary full-output path. `/goalflow` notifications retain Pi's default output limits and state when truncated.

## The separate Pi subagent prerequisite

Pi does not include built-in subagents. GoalFlow does not vendor or install the official Pi subagent example. The `executor`, `scout`, and `remote-ops` files in `templates/pi/agents/` have no effect until a compatible subagent extension discovers them.

Use the subagent example from the same reviewed Pi distribution/version that you run. Preserve its directory layout and at least these two files:

```text
<pi-subagent-example>/
  index.ts
  agents.ts

        copy or symlink to

<pi-agent-dir>/extensions/subagent/
  index.ts
  agents.ts
```

In the Pi source tree, the example is under `packages/coding-agent/examples/extensions/subagent/`; packaged distributions may expose it under `examples/extensions/subagent/`. Review both files before deployment. On Windows, copying avoids symlink privilege and reparse-point surprises. Reload or restart Pi, then verify that the `subagent` tool is available before deploying GoalFlow agent templates.

The official example defaults to user agents under `<pi-agent-dir>/agents/*.md`. It reads project agents under `<project-root>/.pi/agents/*.md` only when a call explicitly selects `agentScope: "project"` or `"both"`; interactive calls normally ask for confirmation before running repository-controlled agents. Project trust and the extension's project-agent confirmation are related safeguards, not a sandbox.

Installing or removing GoalFlow must not install, update, or remove this separate Pi extension.

## Deploy the optional workflow templates

See [`templates/pi/README.md`](../templates/pi/README.md) for the file-by-file target map and checklist. In summary:

- `templates/pi/AGENTS.md` is planner/context guidance. Merge it into `<project-root>/AGENTS.md` for project scope or, only when globally appropriate, `<pi-agent-dir>/AGENTS.md` for user scope.
- `templates/pi/agents/*.md` are definitions consumed by the separate subagent extension. Copy selected files to `<pi-agent-dir>/agents/` for user scope or `<project-root>/.pi/agents/` for explicit project-agent scope.
- Review and merge existing targets; never overwrite them silently.
- `templates/pi/AGENTS.md` is not the repository's singular [`AGENT.md`](../AGENT.md). The singular file is a contributor-facing pointer; Pi context discovery uses `AGENTS.md` or `CLAUDE.md`.

No `pi` manifest resource type in this package points at `templates/pi/`, and there is no postinstall or sync script. `pi install` therefore leaves every template undeployed.

## Updating the managed package

Pi 0.84.1 separates self-update from package update:

```bash
pi update                         # Pi itself only
pi update --self                  # Pi itself only
pi update --extensions            # installed packages only
pi update --all                   # Pi itself and installed packages
pi update <configured-source>     # one package
pi update --extension <source>    # one package
```

Important boundaries:

- A versioned npm source is pinned and skipped by package updates.
- A Git tag or commit ref is pinned. `--extensions` and `--all` reconcile the managed checkout to that configured ref but do not move it to a newer ref.
- To move a pinned Git install, review the new source first, then run `pi install git:github.com/xunishere/goalflow@<new-reviewed-ref>` in the same scope.
- An unpinned Git source can move when package updates run.
- `pi update` never prompts for project trust. Use `--approve` or `--no-approve` deliberately when project settings may be considered.
- Package update does not merge manually deployed templates and does not update Pi's separate subagent extension.

After updating, reload/restart and repeat the layered verification. Keep the previously reviewed ref available until the new runtime and templates are accepted.

## Template update, backup, and three-way merge

Templates are user-managed policy, so update them independently of the package:

1. Record the old GoalFlow ref and hashes of the deployed files.
2. Back up every existing target outside the target filename before changing it.
3. Compare three inputs: the old upstream template, the locally deployed/customized target, and the new upstream template.
4. Merge policy changes deliberately. Do not replace local authority, tool restrictions, paths, models, or security rules merely because upstream changed.
5. Reload/restart Pi and run the template verification checklist.
6. Retain the backup until the merged policy has been exercised successfully.

To roll back, restore the exact backup and reload/restart. To roll back a managed Git package, reinstall the previous exact ref, then verify it. Package rollback does not roll back templates, and template rollback does not change the package.

## Uninstall

Use the exact source identity shown by `pi list` and the same scope used for installation:

```bash
pi remove <configured-source>       # user scope
pi remove <configured-source> -l    # project scope
```

For example, an unpinned Git entry may be removed with `pi remove git:github.com/xunishere/goalflow`; retain the configured ref in the argument when that is what `pi list` reports. `pi uninstall` is an alias for `pi remove`. A local-path install is removed with that listed local source. Then reload/restart and verify the GoalFlow command, tool, and skill are no longer loaded from that scope.

Uninstalling the managed package does not remove:

- manually merged `AGENTS.md` policy;
- files copied to `<pi-agent-dir>/agents/` or `<project-root>/.pi/agents/`;
- Pi's separate subagent extension;
- GoalFlow task stores, `.codex-runtime`, Run artifacts, or user project data;
- an operator-owned local source checkout.

Remove or restore those items only as separate, reviewed actions. If a template target contains unrelated local customization, use the saved base and backup to reverse only the GoalFlow-derived changes.

## Platform and task-store limitations

Pi can discover the package and load the extension/skill on native Windows, and GoalFlow's JSON/help/manifest checks can run there. That is not end-to-end runtime support.

At this target commit, GoalFlow task-store reads and writes require secure `os.open(..., dir_fd=...)` traversal plus `O_DIRECTORY`/`O_NOFOLLOW`. Native CPython on Windows does not provide that combination. Task operations that open a store (including normal init/status/doctor/migration paths) therefore fail closed with `platform lacks secure dir_fd path traversal for task-store I/O`. Git Bash does not change the capabilities of the Windows Python process. Do not present a successful Pi extension startup or `/goalflow --help` as proof that `goalflow_task` can operate on native Windows.

Run task-store workflows with Pi and GoalFlow inside a validated POSIX environment whose Python and filesystem provide the required descriptor semantics. A Linux/macOS environment is the covered design target; a WSL deployment must be validated in that environment and should keep authority data on a filesystem with the required semantics rather than assuming a Windows-mounted path is equivalent.

Other guarded features, including secure input observation, authority-binding verification, migration traversal, and deterministic source packaging, also fail closed when their required descriptor APIs are absent. Verify the exact operation on the target platform before deployment.

On supported platforms GoalFlow rejects detected symbolic links and reparse-like aliases in task, state, lock, and artifact paths. These checks are not a security boundary against a malicious same-account process that can replace filesystem entries concurrently. Directory fsync remains best effort only for explicitly unsupported operations. The target release evidence records that Windows reparse-point execution was not exercised; do not upgrade that gap into a hostile-filesystem claim. Keep task/runtime stores writable only by trusted principals and use explicit roots for automation.

Package installation does not initialize `.codex-runtime` and does not create a task store. Runtime initialization and task-root selection remain explicit GoalFlow operations; see [architecture](architecture.md) and [task records](task-records.md).
