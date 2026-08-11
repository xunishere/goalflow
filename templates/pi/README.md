# Deploying the optional Pi workflow templates

This directory contains reviewable policy templates for a planner-plus-subagent workflow. They are not part of GoalFlow's managed Pi runtime.

The root [`package.json`](../../package.json) declares only the GoalFlow extension and `skills/` directory. Pi has no package resource type for these agent definitions, and GoalFlow has no postinstall or sync script. Consequently:

> `pi install` does not copy, merge, enable, or load anything under `templates/pi/`.

A source file in this directory is not deployed merely because GoalFlow is cloned or installed. A deployed target is not active until the relevant Pi context or separate subagent extension loads it.

## Prerequisite: Pi's separate subagent extension

Pi does not include built-in subagents. These agent definitions require a compatible subagent extension. GoalFlow does not ship or install one.

Pi's official distribution includes an example under `examples/extensions/subagent/` (under `packages/coding-agent/examples/extensions/subagent/` in the Pi source tree). Review the example that matches the Pi version in use, then copy or symlink at least `index.ts` and `agents.ts` together to:

```text
<pi-agent-dir>/extensions/subagent/
  index.ts
  agents.ts
```

Copying is generally simpler on Windows, where creating symlinks may require additional privileges and produces reparse points. Reload or restart Pi and verify that the `subagent` tool exists before deploying these definitions.

The official example searches these agent scopes:

- user: `<pi-agent-dir>/agents/*.md` (the default scope);
- project: `<project-root>/.pi/agents/*.md` only when the call selects `agentScope: "project"` or `"both"`.

Project agent files are repository-controlled prompts. The example normally asks for confirmation before running them in an interactive session. Project trust and that confirmation do not sandbox the subprocess; review the files and repository first.

See the full [Pi deployment guide](../../docs/pi.md) for package installation, trust, update, and removal boundaries.

## Planner and agent relationships

There is intentionally no `planner.md` agent file here.

The main Pi conversation is the planner. Pi loads `AGENTS.md`/`CLAUDE.md` context files, and [`AGENTS.md`](AGENTS.md) gives that main conversation the planning, delegation, evidence, and recovery policy. The planner defines scope, supplies a task packet, reviews bounded results, and communicates with the user. It does not become a leaf subagent.

The three leaf definitions are:

- [`agents/executor.md`](agents/executor.md): command execution and authorized file changes with recoverable task state;
- [`agents/scout.md`](agents/scout.md): bounded read-only discovery and compressed, source-located findings;
- [`agents/remote-ops.md`](agents/remote-ops.md): explicitly authorized remote operations, inheriting the executor state/evidence discipline and adding transport, credential, backup, and post-change checks.

`remote-ops` is a specialized executor, not a fallback for ordinary local work. `scout` does not mutate. Leaf agents do not re-delegate. GoalFlow capability profiles describe authority; these files provide optional host identities that a separately installed extension may invoke.

## File-to-target map

Use `<pi-agent-dir>` for Pi's user configuration directory (normally the platform equivalent of `~/.pi/agent`) and `<project-root>` for the intended project. Do not copy the placeholder strings literally.

| Template source | User-scope target | Project-scope target | Purpose |
| --- | --- | --- | --- |
| `AGENTS.md` | `<pi-agent-dir>/AGENTS.md` | `<project-root>/AGENTS.md` | Planner/context policy loaded by Pi |
| `agents/executor.md` | `<pi-agent-dir>/agents/executor.md` | `<project-root>/.pi/agents/executor.md` | Mutating local execution leaf |
| `agents/scout.md` | `<pi-agent-dir>/agents/scout.md` | `<project-root>/.pi/agents/scout.md` | Read-only discovery leaf |
| `agents/remote-ops.md` | `<pi-agent-dir>/agents/remote-ops.md` | `<project-root>/.pi/agents/remote-ops.md` | Explicit remote-operations leaf |

Project scope is usually safer for planner policy because it limits the instructions to the intended project. User-scope `AGENTS.md` affects every Pi project and should contain only rules meant to be global. User-scope agent definitions are the official subagent example's default and remain available in every project where that extension is loaded.

`<project-root>/.pi/agents/` is consumed by the separate subagent example; it is not one of Pi's built-in extension, skill, prompt, or theme directories. Merely creating it does not enable project agents.

The root repository file [`../../AGENT.md`](../../AGENT.md) is singular and is only a contributor-facing pointer to [`../../CLAUDE.md`](../../CLAUDE.md). It is not this downstream `AGENTS.md` template and is not a substitute deployment target.

## Review and copy procedure

Perform deployment as an explicit configuration change:

1. **Select immutable source.** Record the GoalFlow tag or commit and the hashes of the template files being considered.
2. **Review the prerequisite.** Confirm that the Pi subagent example is separately installed, reviewed, version-compatible, and loaded. Do not assume GoalFlow supplied it.
3. **Choose scope per file.** Planner context and agent identity need not use the same scope. Record each selected target.
4. **Inspect existing targets.** Treat an existing `AGENTS.md` or same-named agent as user-owned configuration. Also check for `AGENTS.override.md`, which can replace `AGENTS.md` for that directory in Pi context discovery.
5. **Back up before mutation.** Save an exact copy of every existing target, with its hash and permissions, in a user-controlled backup location. Do not put credentials or real task data in the repository.
6. **Merge rather than overwrite.** Integrate the relevant policy into an existing planner file. For agent conflicts, either perform a reviewed merge or choose a distinct agent name and update both YAML `name` and every invocation that refers to it.
7. **Use normal files.** Avoid accidental symlink/junction/reparse targets, especially for task-store and security-sensitive paths. Preserve the least permissions required.
8. **Read back the deployed files.** Confirm the intended source, frontmatter, tools, and local customizations survived.
9. **Reload or restart Pi.** `/reload` applies context and resource changes to the session; a restart is the clean fallback.
10. **Run the verification checklist below.** Do not infer successful loading from a copy command alone.

Use the platform's normal file-copy/editor tooling. The target map is deliberately expressed with placeholders so the procedure works with POSIX shells, PowerShell, file managers, configuration management, or a reviewed manual merge.

## Conflicts and local customization

These templates are policy, not generated artifacts. Local differences are expected.

Common conflict points include:

- an existing global or project planner policy with different delegation rules;
- an existing `executor`, `scout`, or `remote-ops` agent name;
- local tool names or a Pi version with a different tool catalog;
- organization-specific approval, evidence, network, credential, or retention rules;
- a different task-root convention or state schema;
- model frontmatter that is unavailable in the local provider configuration.

Keep the stricter applicable security rule when policies overlap. Never silently broaden tools, remote authority, writable targets, credential handling, or project-agent scope to make a template fit. If an agent is renamed, change the YAML `name`, filename for clarity, planner references, and any saved workflow prompt together.

The shipped files intentionally do not pin a model. The active Pi/subagent configuration chooses an available model. A tool list in frontmatter limits what the example passes to a child but is not an operating-system sandbox.

## Native Windows task-state boundary

The templates can be copied and the Pi subagent extension can load on native Windows, but this GoalFlow commit's task-store CLI requires secure POSIX `dir_fd`/no-follow descriptor operations. Native CPython on Windows lacks them, so task operations that open a store fail closed. Git Bash does not change that Python limitation.

Do not claim the executor's recoverable GoalFlow task flow is operational merely because Pi loaded `executor.md`. Run task-state workflows in a validated POSIX Python/filesystem environment, or record the native Windows platform blocker and stop before mutation. Keep this distinction in any local customization.

## Updating templates with a three-way merge

A package update does not update deployed templates. Update them as a separate policy change:

1. Keep the previously deployed upstream template as the **base**.
2. Treat the currently deployed, locally customized file as **local**.
3. Obtain the newly reviewed GoalFlow template as **new upstream**.
4. Back up local and record all three refs/hashes.
5. Compare base-to-local and base-to-new, then merge only the intended upstream changes into local.
6. Recheck frontmatter, target paths, authority, tools, and security rules.
7. Read back, reload/restart, and verify.
8. Update the recorded upstream ref only after acceptance.

Do not use a one-way sync that erases local policy. This repository currently includes no template manifest, synchronization helper, or postinstall action. Such automation would require a future design with explicit ownership, conflict, backup, and rollback semantics.

## Rollback and removal

Rollback is file-specific:

1. Stop invoking the affected project agents.
2. Restore the exact pre-change backup or reverse only the GoalFlow-derived hunks in a shared file.
3. Read back and hash the restored target.
4. Reload/restart Pi.
5. Verify that the prior context and agent set are active.

Removing the GoalFlow package does not remove these files. Removing these files does not uninstall the GoalFlow package or Pi's subagent extension. Removing the subagent extension makes agent definitions inert but does not delete them.

Do not delete `.pi-tasks`, `.codex-runtime`, task artifacts, sessions, or project data as part of template rollback. Those have separate retention and recovery decisions.

## Verification checklist

### Deployment evidence

- [ ] The selected GoalFlow source tag/commit and template SHA-256 values are recorded.
- [ ] Every target is the intended user or project path and is a normal file.
- [ ] Existing targets were backed up before editing.
- [ ] Local policy and unrelated content remain intact.
- [ ] YAML frontmatter names and tool lists match the intended invocation.

### Pi loading

- [ ] Pi's separately installed `subagent` extension loads without a diagnostic.
- [ ] The `subagent` tool is available in a fresh or reloaded session.
- [ ] The intended `AGENTS.md` appears among Pi's loaded context files; an `AGENTS.override.md` is not unexpectedly replacing it.
- [ ] Project settings/resources have the intended trust decision.
- [ ] User agents are invoked with the default user scope, or project agents are invoked only with explicit `agentScope: "project"`/`"both"` and reviewed confirmation.

### Safe behavior

- [ ] A bounded `scout` trial performs read-only discovery and returns concise paths/locations.
- [ ] An `executor` is given a unique task ID, explicit workspace/task root, allowed targets, and acceptance checks before mutation.
- [ ] `remote-ops` is not exercised without an explicit host reference, authentication method, allowed targets, and post-change checks.
- [ ] Large evidence remains in the delegated task's artifact directory rather than the planner context.
- [ ] No test writes to real credentials, sessions, active task stores, or unrelated user configuration.

Passing this checklist shows only the checked deployment and behavior. It does not turn Pi project trust, frontmatter tool lists, or GoalFlow task records into a sandbox or authenticated identity boundary.
