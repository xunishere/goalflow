# GoalFlow

GoalFlow contains two local, dependency-free workflow layers:

- a Codex-only personal plugin for deterministic Goal/Stage/Run orchestration; and
- an optional TaskFlow CLI plus reviewable Pi templates for planner/subagent task-state hygiene.

The Codex plugin still installs no hooks, MCP/app services, daemon, dispatcher, custom agents, or project instructions. TaskFlow does not dispatch agents or modify Pi configuration; its templates are examples that must be reviewed and copied manually. No license file is currently included.

## Install

The personal marketplace entry is `~/.agents/plugins/marketplace.json` and points to `~/plugins/goalflow`. In Codex, install `goalflow@personal`, restart the Desktop app or start a new CLI session, enable GoalFlow, and invoke the GoalFlow skill. Plugin installation itself does not alter any project.

Verify the source bundle before installing:

```bash
python3 ~/.codex/skills/.system/plugin-creator/scripts/validate_plugin.py ~/plugins/goalflow
python3 ~/plugins/goalflow/scripts/goalflow.py --version
python3 ~/plugins/goalflow/tests/test_goalflow.py -v
```

## Recoverable subagent tasks

Resolve the task store explicitly or from a workspace, then initialize one bounded task:

```bash
python3 scripts/taskflow.py --workspace /path/to/project root
python3 scripts/taskflow.py --task-root /path/to/task-store init audit-docs \
  --title "Audit docs" --step inventory --step validate
python3 scripts/taskflow.py --task-root /path/to/task-store status
python3 scripts/taskflow.py --task-root /path/to/task-store doctor
```

Resolution priority is `--task-root`, `$GOALFLOW_HOME/tasks`, the nearest Git root's `.pi-tasks`, then `~/.pi-tasks`. Schema v2 records lifecycle states including `blocked`, `canceled`, and `abandoned`, plus heartbeat and workspace identity. Writes are atomic and use a per-task exclusive lock. `done`, `failed`, `canceled`, and `abandoned` are immutable terminal states; use a new task ID rather than silently reopening one.

Task entries and artifact path components must be normal directories/files, not symlinks, Windows junctions, or other reparse points. TaskFlow rejects detected links before reading task state. The task root itself is canonicalized, so an explicitly selected root may resolve through a link, but links beneath that boundary fail closed.

Legacy task migration is dry-run by default and durably backs up each changed state before replacing it in `--apply` mode. Apply mode always requires an explicit `--task-root`; environment, Git, and home discovery are preview-only fallbacks:

```bash
python3 scripts/taskflow.py --task-root /path/to/copied-task-store migrate
python3 scripts/taskflow.py --task-root /path/to/copied-task-store migrate --apply
```

See [docs/pi-task-workflow.md](docs/pi-task-workflow.md), [assets/task-state.schema.json](assets/task-state.schema.json), and [templates/pi/](templates/pi/). Never run migration tests against an active real task store.

## Initialize a Codex GoalFlow project

Initialization is explicit and two phase:

```bash
python3 ~/plugins/goalflow/scripts/goalflow.py --project-root /path/to/project init plan --runtime-id project-flow > /tmp/goalflow-init.json
```

Read the plan and its `plan_sha256`, then apply the saved bytes:

```bash
python3 ~/plugins/goalflow/scripts/goalflow.py --project-root /path/to/project init apply --plan /tmp/goalflow-init.json --confirm-sha <plan_sha256>
```

All ordinary GoalFlow-owned mutable state remains beneath `/path/to/project/.codex-runtime`. Every mutation requires the current `--expected-revision` and fails closed on stale state, hash drift, identity mismatch, path escape, secrets, or lock anomalies.

Use `inspect`, `validate`, `list-goals`, and `recover` for bounded reads. Lifecycle groups are `goal`, `stage`, `run`, `lock`, legacy `accept`, and `assurance`; `--help` lists exact arguments. A writing Run must acquire the global repository writer slot with targets exactly equal to its manifest.

## Snapshot assurance review

`goal create` always creates an explicit `format_version: 2` assurance Goal and safely defaults to the immutable built-in `paper-review-v1` policy. That profile name is accepted only for its exact built-in content. Custom policy files are normalized to a content-addressed `custom-sha256-…` profile. The only way to create an old-format Goal is the visibly separate compatibility entry point `goal create-legacy --compatibility-confirm legacy-v1`. Reading or mutating one otherwise requires global `--compatibility-mode legacy-v1`; `goal assurance-enable` and legacy `accept` are explicit compatibility entry points themselves. A nonterminal legacy Goal can migrate with `assurance-enable`, while legacy `accept record` is forbidden for v2 Goals.

```bash
python3 scripts/goalflow.py --project-root /path/to/project goal create \
  --goal-id paper --objective "Submit paper" --expected-revision 0
python3 scripts/goalflow.py --project-root /path/to/project goal assurance-enable \
  --goal-id existing --assurance-profile paper-review-v1 --expected-revision <revision>
```

The policy separately controls required validation, whether self-attested validation is allowed, assessment types/limitations, final human self-attestation, included artifacts, and independent full/targeted budgets. Contradictory policy definitions fail closed. `paper-review-v1` requires GoalFlow-executed validation; a caller-written `"passed"` record is marked `self_attested_unverified` and does not satisfy that gate.

`validation-run` executes one bounded direct argv command with `shell=False`, a timeout, output hashing/truncation limits, an executable hash, exit code, and exact path/size/hash evidence. It records execution but is not an OS sandbox, so the trusted user must choose a non-mutating validator. The command file is `{"argv":["python","-m","pytest"],"evidence":["paper.md"]}`. Shell executables are refused. GoalFlow invokes no assessment model.

```bash
python3 scripts/goalflow.py --project-root /path/to/project assurance validation-run --goal-id paper --run-id draft --check-id tests --command-file validation-command.json --expected-revision <revision>
python3 scripts/goalflow.py --project-root /path/to/project assurance snapshot-create --goal-id paper --expected-revision <revision>
python3 scripts/goalflow.py --project-root /path/to/project assurance assessment-record --goal-id paper --record assessment.json --expected-revision <revision>
python3 scripts/goalflow.py --project-root /path/to/project assurance approval-record --goal-id paper --record approval.json --expected-revision <revision>
```

Snapshots bind selected Run/Manifest/Result digests plus manifest inputs, current deliverables, policy-selected Run artifacts, and claimed Result artifacts. Regenerated Runs and files are compared exactly during reverify. Git state is deliberately absent: it is neither claimed nor used as a gate; only the explicit scoped files are authoritative. Every validation/assessment/approval record has monotonic sequence and category-local `supersedes_sha256`; the latest same-snapshot/category decision wins, so a later reject/revise/revoke invalidates an older positive decision.

Assessment is always advisory. Final human approval is explicitly `final_human_self_attestation`; actor labels and separation claims are `self_attested_unverified`, not identity proof. A policy requesting verified identity fails closed because this CLI has no trusted identity provider. See [the assurance profile and checklist](skills/goalflow/references/assurance.md).

Scoped reads reject links/reparse points, Windows ADS/device/tail-dot aliases, and case aliases; they enforce per-file/total limits and hash through one handle with before/after identity/size/mtime checks. This detects ordinary drift and many races but cannot defend against a malicious process with local write access that can replace bytes concurrently at the filesystem/kernel boundary.

## Migration safety

GoalFlow v1 migrates only completed or explicitly quiesced legacy snapshots. The user must stop all legacy sessions and keep them stopped through cutover. GoalFlow performs two hash checks and fails closed on detected drift, but Codex cannot mechanically fence an unaware stale session.

Migration is caller-bounded, copy-only, and tombstone-first. It never scans for legacy truth. Use `migrate classify`, `attest-quiescence`, `preflight`, `stage`, `validate`, and `cutover` only with a separately reviewed plan that grants exact authority over every named checkpoint and routing path. `rollback` deliberately refuses without a separately authorized exact restore plan.

## Runtime model

`.codex-runtime/state.json` is the sole checkpoint. Goal, snapshot, validation, assessment, and approval records are canonical, content-addressed immutable objects; each mutation publishes objects first and atomically replaces the checkpoint last. The mutation mutex and repository writer slot have no lease and are never stolen based on age. Recovery follows references only and reports one next action.

See the Skill references for the full contract, runtime layout, capability profiles, and migration boundary.
