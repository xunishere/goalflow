# Using GoalFlow with Codex

GoalFlow's Codex integration is a local plugin manifest plus the same shared skill and Python core used by the other hosts. It is not a direct-from-Git installer and it does not initialize a project during plugin installation.

The commands in this guide follow Codex's Plugin Creator installation/update guidance available with the current plugin manifest validator. Codex builds that do not expose the documented `codex plugin` command group need their own supported plugin-management flow; stop rather than substituting guessed commands.

## Deployment layers

| Layer | Source or owner | Activation evidence |
| --- | --- | --- |
| Reviewed GoalFlow source | A local checkout of this repository at a recorded tag/commit | Remote, commit, clean status, and manifest hashes match the review |
| Plugin manifest | [`.codex-plugin/plugin.json`](../.codex-plugin/plugin.json) | Codex's plugin validator accepts the source tree |
| Marketplace registration | Host-owned personal or other local `marketplace.json` | The selected local marketplace resolves `goalflow` to the reviewed source |
| Installed Codex plugin | Codex plugin manager | `codex plugin add goalflow@<marketplace>` succeeds and the installed plugin is reported by the host |
| Loaded thread | A new Codex thread after install/reinstall | The GoalFlow skill is available and can invoke the expected local core |
| Project runtime/data | Explicit GoalFlow CLI operations in the selected project | `.codex-runtime` or a task store exists only after an authorized runtime/task operation |

These layers are not interchangeable. A repository containing `.codex-plugin/plugin.json` is not automatically a marketplace, an installed plugin, or a loaded thread. Conversely, `.codex-runtime` is GoalFlow project authority/data, not proof that the Codex plugin is currently installed or loaded.

## What `plugin.json` does

The current manifest declares:

- plugin name `goalflow`;
- strict-semver version `0.4.0+codex.20260811025150`;
- `skills: "./skills/"`;
- descriptive interface metadata and starter prompt.

It does **not** declare a hook, MCP server, app, command, custom agent, marketplace, installer, or postinstall action. The manifest lets Codex discover the shared GoalFlow skill. That skill then instructs Codex how to invoke `scripts/goalflow.py`; the manifest itself does not execute Python or mutate a project.

The Pi extension is not a Codex component. Codex does not gain Pi's `/goalflow` command or `goalflow_task` tool from this manifest.

The repository currently has no `.agents/plugins/marketplace.json`, no Codex-specific template directory, and no source-sync script. The supported installation boundary is therefore a reviewed **local** source registered in a host-owned personal/local marketplace.

## Prerequisites and trust

- A Codex build with local plugin/marketplace support and the documented `codex plugin` commands, or an equivalent supported plugin-management UI.
- Python 3.11 or newer; GoalFlow uses `datetime.UTC` and has no third-party Python runtime dependency.
- Git for tag/commit pinning and source updates.
- A local marketplace controlled by the user or organization.
- Permission to run reviewed local skills and Python code with the Codex process's user permissions.

Review at least `.codex-plugin/plugin.json`, `skills/goalflow/SKILL.md`, its referenced documents, and `scripts/goalflow.py` before registering the source. GoalFlow installs no daemon, hook, MCP server, dispatcher, scheduler, or custom agent. There is no license file in the current repository, so confirm policy before use.

A local plugin and its skill are trusted code/instructions, not a sandbox. Keep the plugin checkout and project/task stores writable only by trusted principals. Plugin installation does not authenticate GoalFlow actor labels or make model output authoritative.

## Prepare a reviewed and pinned local source

Codex's default personal marketplace convention resolves `./plugins/goalflow` to `<user-home>/plugins/goalflow`. A different local marketplace may use a source location appropriate to its marketplace root. Do not overwrite an existing directory or discard local changes.

For an exact commit:

```bash
git clone https://github.com/xunishere/goalflow.git <goalflow-source>
git -C <goalflow-source> switch --detach 8852d1105fdeeefb6ca540f27d3af1a3d0be1eac
git -C <goalflow-source> rev-parse HEAD
git -C <goalflow-source> remote get-url origin
git -C <goalflow-source> status --short
```

For a release tag, replace the commit with `<reviewed-tag>`, then record the resolved commit:

```bash
git -C <goalflow-source> switch --detach <reviewed-tag>
git -C <goalflow-source> rev-parse HEAD
```

Do not claim a tag exists until it has been fetched and resolved. An exact commit is the strongest Git identity here.

A local marketplace source path does not make Codex pin Git. The operator owns the checkout and must keep it at the recorded ref. Source presence and Git pinning happen before marketplace registration.

## Validate the plugin source

At minimum, parse the manifest and run the repository's focused manifest test:

```bash
<python-3.11> -m json.tool <goalflow-source>/.codex-plugin/plugin.json
<python-3.11> <goalflow-source>/tests/test_goalflow.py \
  GoalFlowContractTests.test_plugin_manifest_and_schemas_are_valid_json -v
```

When Codex's Plugin Creator system skill is available, run its official validator as well. It requires a Python environment with its YAML dependency:

```bash
<python-with-yaml> <codex-plugin-creator>/scripts/validate_plugin.py <goalflow-source>
```

That validator checks the required manifest/interface fields, strict semver, accepted keys, skill frontmatter, companion declarations, URLs, and referenced assets. The target commit passes that validator. This proves manifest conformance only; it does not prove marketplace registration, installation, thread loading, model access, or project health.

## Register and install from the personal marketplace

The default personal marketplace file is the platform equivalent of:

```text
<user-home>/.agents/plugins/marketplace.json
```

Codex discovers that default file implicitly. Do **not** run `codex plugin marketplace add` for the default personal path.

This repository does not create or edit the personal marketplace. Use Codex's supported Plugin Creator/management flow to add a reviewed local entry whose:

- entry name is `goalflow`;
- local source resolves to the selected `<goalflow-source>` (the default convention is `./plugins/goalflow`);
- policy and category are explicitly reviewed;
- top-level marketplace `name` is recorded.

The expected host-owned entry shape from Codex's plugin specification is:

```json
{
  "name": "goalflow",
  "source": {
    "source": "local",
    "path": "./plugins/goalflow"
  },
  "policy": {
    "installation": "AVAILABLE",
    "authentication": "ON_INSTALL"
  },
  "category": "Productivity"
}
```

This example documents the current host contract; it is not a file shipped or automatically written by GoalFlow. Preserve unrelated marketplace entries and ordering. Initial marketplace creation/registration is an explicit host-configuration action.

Read the actual top-level marketplace name instead of assuming it is `personal`. Then install:

```bash
codex plugin add goalflow@<marketplace-name>
```

The shorthand below is correct only when the configured marketplace's top-level name is exactly `personal` and its `goalflow` entry points at the reviewed source:

```bash
codex plugin add goalflow@personal
```

Start a **new Codex thread** after installation. A pre-existing thread is not proof that new skills or tools were picked up; restarting Codex is the clean fallback when required by the host. The inspected Codex guidance does not document an in-thread GoalFlow reload command, so this guide does not claim one.

### Non-default local marketplace

A non-default team/repository marketplace is not discovered implicitly. It must have its own reviewed `.agents/plugins/marketplace.json` and GoalFlow entry outside this repository's current tree. Configure that marketplace root first:

```bash
codex plugin marketplace add <path-to-non-default-marketplace-root>
codex plugin add goalflow@<marketplace-name>
```

Do not pass the GoalFlow repository root to `codex plugin marketplace add`: this commit does not contain a marketplace manifest. Confirm that the selected marketplace is local and points at the source being edited. If it points elsewhere or is not local, stop and resolve that mismatch before installing.

## Automatic and manual actions

| Action | Responsibility |
| --- | --- |
| Clone, review, and pin the source | Manual/operator-owned |
| Create or update the personal/local marketplace entry | Manual host configuration; GoalFlow does not do it |
| Install the declared plugin after `codex plugin add` | Codex host action explicitly requested by the user |
| Load the newly installed skill | Codex does this for a new thread; starting that thread/restart is manual |
| Select a Python 3.11+ executable and trusted project | Manual/operator-owned |
| Create `.codex-runtime` or a task store | Never part of plugin install; only an explicit GoalFlow command |
| Deploy custom agents or templates | Not implemented; there is no Codex template target in this repository |
| Update, merge local changes, back up, roll back, or uninstall | Manual and separately verified |

## Verify registration, installation, and loading

Use evidence for each layer:

1. **Source:** `git rev-parse HEAD`, remote URL, clean status, and file hashes match the review.
2. **Manifest:** JSON parsing, the focused repository test, and the Codex validator pass.
3. **Marketplace:** inspect the host-owned entry and confirm its name/source resolve to this local checkout.
4. **Host catalog/install state:** use the Codex plugin manager and, where available, `codex plugin list` to confirm which configured local marketplace surfaces `goalflow`. A listing alone is not proof that an old thread loaded it.
5. **Fresh-thread load:** after `codex plugin add`, start a new thread and confirm the GoalFlow skill is available without a plugin diagnostic.
6. **Read-only core exercise:** in a disposable/test project, ask the loaded skill to perform the documented read-only `inspect`, or run direct CLI help with the verified interpreter.

```bash
codex plugin list
<python-3.11> <goalflow-source>/scripts/goalflow.py --help
<python-3.11> <goalflow-source>/scripts/goalflow.py task --help
```

Direct Python success proves the core can execute; it does not prove Codex loaded the plugin. Likewise, a newly created `.codex-runtime` would prove an explicit runtime initialization occurred, not that marketplace/install state is correct.

Plugin installation itself must not alter a project. GoalFlow runtime initialization remains explicit and two phase:

```bash
<python-3.11> <goalflow-source>/scripts/goalflow.py \
  --project-root <project-root> init plan --runtime-id <runtime-id> > <owned-plan-file>
<python-3.11> <goalflow-source>/scripts/goalflow.py \
  --project-root <project-root> init apply \
  --plan <owned-plan-file> --confirm-sha <plan-sha256>
```

Do not run initialization merely to test plugin loading. A read-only help/inspect check is sufficient for that layer.

## Python interpreter boundary

The Pi adapter honors `GOALFLOW_PYTHON`; the Codex manifest does not. The shared skill's examples use `python3`, so verify that `python3` resolves to Python 3.11+ in the environment Codex launches. If the platform uses another name, invoke the core with the explicit `<python-3.11>` executable and document that host configuration. Do not conclude the plugin is broken merely because an older or missing default interpreter was selected.

On Windows, use the equivalent user-profile paths and an available interpreter command such as a verified `python`, `python3`, or `py -3.12`. Do not put a machine-specific absolute path into repository documentation or shared marketplace metadata. Selecting a newer native Windows interpreter fixes version/name mismatches but does not supply the POSIX descriptor APIs required by task-store and other guarded operations; see [Platform and security limits](#platform-and-security-limits).

## Version, pin, and update boundary

Three versions/identities matter:

- the Git tag/commit of the local source;
- `.codex-plugin/plugin.json` `version`;
- the marketplace name/source that Codex installs.

The target manifest's `+codex.<token>` suffix is semver build metadata used as a Codex cachebuster. It does not pin the Git checkout and it is not a substitute for recording the commit.

For a reviewed release update:

1. Record and back up the current source ref, manifest hash, and marketplace mapping.
2. Fetch the candidate in an operator-owned checkout without discarding local work.
3. Review and select the exact new tag/commit.
4. Re-run repository checks and the Codex validator.
5. Confirm the marketplace still resolves to that checkout.
6. Reinstall with the existing marketplace name:

   ```bash
   codex plugin add goalflow@<marketplace-name>
   ```

7. Start a new thread and repeat layered verification.
8. Keep the previous commit/source available until acceptance.

The inspected Codex guidance documents reinstall via `codex plugin add`; it does not document a separate `codex plugin update` command, so this guide does not invent one.

### Local development without a new release version

If an existing local plugin source changed but its release version did not, Codex's official Plugin Creator provides a cachebuster helper:

```bash
<python-3.11> <codex-plugin-creator>/scripts/update_plugin_cachebuster.py \
  <goalflow-source>
```

The helper preserves everything before `+` and replaces the suffix with one `+codex.<UTC-token>` value. This is a host-supplied development helper, not a GoalFlow script. It modifies the local tracked manifest, so back up or use a disposable development branch and do not commit the change as a release version unless the release process explicitly intends it. Validate, reinstall with `codex plugin add`, and start a new thread.

During iterative updates, do not hand-edit `marketplace.json` or Codex configuration merely to force reload. First confirm the existing entry already points at the source being edited.

## Rollback

Keep an immutable previous checkout or recorded previous commit and marketplace mapping.

1. Stop testing in the affected thread.
2. Restore/switch the operator-owned source to the previous exact commit, without discarding unrelated work.
3. Restore the previous manifest if a local cachebuster edit was made.
4. Re-run manifest validation.
5. Reinstall the previous source with `codex plugin add goalflow@<marketplace-name>`.
6. Start a new thread and verify the previous skill/core behavior.

Rollback of the plugin does not roll back project runtime state, task records, or business files. Use GoalFlow's own revision, recovery, and migration rules for those data planes. Never delete `.codex-runtime` or `.pi-tasks` as a plugin rollback shortcut.

## Uninstall or disable

Use Codex's plugin manager to disable or uninstall the `goalflow` installation from the intended marketplace, then start a new thread and verify that GoalFlow is no longer loaded from that installation.

The inspected Codex Plugin Creator guidance does not specify a CLI `remove` or `uninstall` command. This guide therefore does not claim one. Check the exact Codex build's plugin help or use its supported plugin-management UI rather than guessing a destructive command.

Treat these as separate cleanup decisions:

- removing/disabling the installed plugin;
- removing a host-owned marketplace entry;
- unregistering a non-default marketplace;
- deleting an operator-owned local checkout;
- retaining or archiving project `.codex-runtime`, task stores, and artifacts.

Back up shared marketplace configuration before changing it and preserve unrelated entries. Uninstalling a plugin does not authorize deletion of project data. Conversely, retaining source or a marketplace entry does not prove the plugin remains installed or loaded.

## Templates, agents, and project context

There is no `templates/codex/` directory in this commit. Do not copy [`templates/pi/`](../templates/pi/) into Codex paths or claim that Codex loads it. Those files target Pi context plus Pi's separate subagent example.

The shared GoalFlow skill describes Explorer, Planner, Executor, Reviewer, and Validator **capability profiles**. They are not installed Codex identities. GoalFlow does not write `AGENTS.md`, `.codex/agents`, or business files and does not dispatch a custom agent automatically.

The repository's singular [`AGENT.md`](../AGENT.md) is a contributor-facing pointer to [`CLAUDE.md`](../CLAUDE.md). It is source documentation, not a deployed Codex project context file. Plugin installation does not copy either file into another project.

## Platform and security limits

Plugin manifest validation, source registration, and basic CLI help can work on native Windows when the Codex host and Python 3.11+ are available. That is not end-to-end GoalFlow runtime support.

At this target commit, task-store I/O requires secure `os.open(..., dir_fd=...)` traversal plus `O_DIRECTORY`/`O_NOFOLLOW`. Native CPython on Windows lacks that combination, so task operations that open a store fail closed with `platform lacks secure dir_fd path traversal for task-store I/O`. Secure input observation, authority-binding verification, migration traversal, and deterministic source packaging have related descriptor requirements and also fail closed when those APIs are absent.

Run those operations in a validated POSIX Python/filesystem environment. A WSL deployment must be validated inside that environment and should not assume a Windows-mounted authority path has equivalent semantics. Do not treat plugin visibility in the Codex app, manifest validation, or direct `--help` success as proof that native Windows task/runtime operations work.

On supported platforms GoalFlow rejects detected symbolic links and reparse-like aliases in runtime/task authority paths. These controls do not make traversal race-proof against a malicious same-account writer, and directory fsync is best effort only for explicitly unsupported operations. The target release evidence records that Windows reparse-point execution was not exercised. Keep authority stores local and writable only by trusted principals; do not claim hostile-filesystem isolation.

No active plugin install, marketplace update, host configuration, or live model call was performed by the target release's offline evidence beyond a documented reinstall from an already configured local personal marketplace. This guide preserves that evidence boundary.

## Not implemented in this repository

A future release could consider a reviewed marketplace manifest, source/template synchronization helper, or explicit deployment tooling with ownership, conflict, backup, rollback, and platform tests. None exists in this commit. There is no `manifest.json` automation, sync script, or postinstall deployment, and this guide does not treat those future ideas as current behavior.
