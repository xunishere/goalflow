# Capability and assurance roles

## Run capability profiles

| Profile | Authority | Result |
|---|---|---|
| Explorer | Bounded read-only evidence | Evidence and short result |
| Planner | Bounded design/planning outputs | Declared artifacts and short result |
| Executor | Exact locked targets and Run artifacts | Implementation Result; no review authority |
| Reviewer | Read-only semantic review | Findings and recommendation |
| Validator | Legacy-v1 compatibility check | Legacy verdict only |

Profiles describe capabilities, not installed identities. GoalFlow does not add custom agent files or authenticate a process. Leaves stay within the Manifest, do not re-delegate, and return bounded records.

An Executor should own one homogeneous bounded implementation Run: one observable objective, one exact target set, and shared checks. Small corrections found before validation remain in that Run; a new Run is reserved for a materially different attempt or rework after an actual revise decision. This grouping is workflow guidance and adds no alternate batch record to the strict format-2 schemas.

## Assurance actors

Assurance roles are records, not authenticated capability profiles:

- GoalFlow itself executes validation argv and records `tool_executed_local`, or marks imported manual claims `self_attested_unverified`;
- a model/expert assessor is always `advisory_self_attested` and can never give final approval;
- a claimed human approver records `final_human_self_attestation` for the exact snapshot.

Actor type, ID, author role, and separation are statements supplied to a trusted single-user local workflow. Matching or different actor strings provide no identity or independence guarantee. The paper policy requires a separation claim but labels it `self_attested_unverified`. Policies requesting verified identity fail closed because there is no trusted provider. A future host hook may add verifiable identity, but it is not implemented here.
