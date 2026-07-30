# Assurance profile and checklist

## Formats and compatibility

New `goal create` records have `format_version: 2` and assurance enabled; omission of flags never selects legacy behavior. The safe default is `paper-review-v1`. Its name is bound to one exact built-in policy, so a policy file cannot reuse the name with weaker settings. A custom policy supplied with `profile: custom` is normalized to `custom-sha256-<policy-content-digest>`.

Old Goal objects without `format_version` and `assurance` are compatibility `legacy-v1`. Creation requires `goal create-legacy --compatibility-confirm legacy-v1`; ordinary reads/mutations require global `--compatibility-mode legacy-v1`. `goal assurance-enable` and legacy `accept` are explicit compatibility entries and need no additional flag. Upgrade applies only to nonterminal Goals, and legacy `accept record` never applies to format 2.

## Mechanisms

1. **validation** is an observed local tool execution at a bound Run Result;
2. **assessment** is a model/expert semantic opinion on an immutable snapshot and is always advisory;
3. **approval** is a final human self-attestation on that snapshot.

The policy controls whether each gate is required, whether manual validation is allowed, assessor types and required limitations, human role/separation claim, artifact inclusion, and full/targeted budgets. Unsupported or contradictory definitions fail closed. A verified-identity requirement fails because no trusted host identity provider is configured.

`paper-review-v1` requires tool-executed validation, explicit assessment limitations, complete full assessment coverage, and final self-attestation by a claimed human author. It permits 2 full assessments and 4 exact-delta targeted reassessments.

## Validation

`assurance validation-run` accepts a bounded command file:

```json
{"argv":["python","-m","pytest"],"evidence":["paper.md"]}
```

GoalFlow runs direct argv with `shell=False`, refuses common shell executables, applies a 60-second timeout, records the resolved executable hash and exit code, and stores hashes/lengths—not raw text—for bounded stdout/stderr. Evidence paths must exactly cover that Run's assurance scope. Files are securely re-observed at snapshot and completion. This is an execution recorder, not an OS sandbox: the trusted local user must choose a non-mutating validator.

`assurance validation-record` is retained for compatibility with external/manual workflows. Its record is `self_attested_unverified`. It does not satisfy the default gate; only a custom policy with `allow_self_attested: true` may accept it.

## Snapshot and decision order

The snapshot derives the latest Run for every project deliverable and binds exact Manifest/Result objects. Its files include manifest inputs, all current deliverables, configured declared Run artifacts, and configured claimed Result artifacts. Each has path, size, SHA-256, source Run IDs, and roles. Regenerated Runs and regenerated files are compared exactly on reverify. Git metadata is not recorded and is not a gate.

Validation, assessment, and approval records receive a global sequence and category-local `supersedes_sha256`. Effective state uses the latest record for the same bound subject/snapshot and category. Thus failed/self-attested validation can supersede a passing validation, `accept → revise` removes effective assessment acceptance, and `approve → reject/revoke` removes effective approval.

Assessment findings use strict severity (`blocker`, `major`, `minor`, `info`) and status (`open`, `resolved`, `accepted_risk`) enums. An accept verdict cannot contain an open blocker or major. Full coverage exactly equals every snapshot Run/path; targeted coverage exactly equals a changed child delta and requires a currently accepted full parent.

## Identity boundary

`model` and `expert` actor labels are self-attested and advisory. Final approval has `assurance_level: final_human_self_attestation`. Its human type, actor ID, author role, and separation claim are local statements, not authenticated identity or cryptographic independence. Merely changing an actor string proves nothing. A future host integration may provide trusted identity, but this CLI has no such provider and does not pretend otherwise.

## Filesystem boundary

Snapshot, reverify, migration observation, and validation evidence require persisted POSIX `/` paths and structurally reject backslashes, parent escape, Windows ADS/device names (including extensions), and trailing dot-space aliases. A separate scoped-path policy rejects secret/credential/token and private-key-like components; filesystem observation also rejects symlink/reparse components and case-fold aliases. They enforce 16 MiB per scoped file, 64 MiB per snapshot, 32 MiB validation evidence, and 1 MiB captured output limits. Hashing uses one open handle and compares pre/post identity, size, and mtime.

These checks handle accidental drift and common replacement races. They do not isolate GoalFlow from a malicious local process with write/admin access or guarantee filesystem/kernel behavior under hostile concurrent replacement.

## Final checklist

- [ ] Goal is format 2, or legacy compatibility/migration was explicit.
- [ ] Policy profile/content binding and satisfiability validate.
- [ ] Latest selected Runs have bound canonical Manifest/Result objects.
- [ ] Latest required validation is passing and policy-acceptable.
- [ ] Snapshot exactly covers inputs, deliverables, enabled Run artifacts, and enabled claims.
- [ ] Current effective assessment has complete coverage and no open blocker/major on accept.
- [ ] Current effective approval is an explicit human self-attestation of this snapshot.
- [ ] No later revise/reject/revoke supersedes either positive decision.
- [ ] Reverify reports no object, scope, file, or evidence drift.
