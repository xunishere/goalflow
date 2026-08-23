# Capacity-aware load routing

`goalflow route` is a pure proposal function for a host that already has a trusted, fresh snapshot of compatible agent candidates. It validates one bounded JSON request and emits one deterministic JSON decision to standard output. It does not discover telemetry, reserve capacity, mutate health, queue, schedule, create an agent, or dispatch work.

Invoke it before creating a host-native leaf agent when two or more compatible candidates are available:

```bash
python3 scripts/goalflow.py route --request /safe/route-request.json
```

The request file must be a regular file reached through no-follow path traversal, must not change while read, and is bounded by the CLI's JSON input limit. JSON must be UTF-8 with no duplicate keys or non-finite extension values.

## Compose with a model or role router

Capacity routing and model/role routing are separate protocols. A `route-codex-subagents` request or RoutePlan may select a model, reasoning effort, role, or proposed agent identity, but it is not a GoalFlow capacity request and must never be passed to `goalflow route`. GoalFlow deliberately reports that recognizable mismatch before generic schema validation.

At the host's final pre-spawn branch, keep the two outputs distinct and use this order:

1. Obtain any separate model/role proposal without creating an agent.
2. Observe fresh per-candidate host capacity and build a separate `goalflow_route_request`. Every candidate ID must map one-to-one to an identity the native creation tool can address.
3. Invoke `goalflow route`, then validate the exact decision schema, repeated request identity, status/reason pair, and selected-candidate membership.
4. Immediately re-observe host admission state. Discard the proposal and route a new snapshot if compatibility, capacity, health, circuit, or cooldown changed.
5. Only then create the native child addressed by `selected_candidate_id`, while applying any independently selected model/effort/role settings.

If the native creation tool cannot address `selected_candidate_id`, the host must fail closed or keep the work with the parent. Substituting another target, launching first and routing later, or treating a model-router plan as a GoalFlow request means GoalFlow did not control that launch.

## Strict request shape

The top-level object and every nested object have exact key sets; unknown or missing keys fail closed. The request is:

```json
{
  "schema_version": 1,
  "record_type": "goalflow_route_request",
  "request_id": "run-42-route-1",
  "decision_time": "2026-08-13T08:00:00Z",
  "algorithm": {
    "name": "power_of_two",
    "choice_count": 2
  },
  "required": {
    "profile": "Executor",
    "result_profile": "control"
  },
  "candidates": [
    {
      "id": "executor-a",
      "profiles": ["Executor"],
      "result_profiles": ["control", "decision"],
      "weight": 2,
      "active": 1,
      "pending": 0,
      "max_concurrency": 4,
      "enabled": true,
      "healthy": true,
      "circuit_open": false,
      "cooldown_until": null
    }
  ]
}
```

Field constraints are strict:

- `schema_version` is the integer `1`; `record_type` is exactly `goalflow_route_request`.
- `request_id` and candidate `id` values match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Candidate IDs are unique.
- `decision_time` and non-null `cooldown_until` values are timezone-bearing ISO 8601 timestamps with seconds and either no fractional seconds or 1–6 fractional digits; timestamps are compared in UTC.
- `algorithm.name` is `least_loaded` or `power_of_two`. `choice_count` is an integer from 1 through 24.
- `required.profile` and entries in `profiles` are among `Explorer`, `Planner`, `Executor`, `Reviewer`, and `Validator`.
- `required.result_profile` and entries in `result_profiles` are among `control`, `decision`, and `evidence`.
- `candidates` contains 1 through 24 objects. Each profile list is non-empty, contains no duplicates, and contains only permitted values.
- `weight` is an integer of at least 1. `active` and `pending` are non-negative integers. `max_concurrency` is null or an integer of at least 1.
- `enabled`, `healthy`, and `circuit_open` are booleans. `cooldown_until` is null or a valid timestamp.

Boolean values do not count as integers. Route integers are additionally bounded by the implementation's resource-safety limit.

## Eligibility and selection

A candidate is eligible only when all of these conditions hold:

- `enabled` and `healthy` are true, while `circuit_open` is false;
- it supports both `required.profile` and `required.result_profile`;
- `max_concurrency` is null, or `active + pending < max_concurrency`;
- `cooldown_until` is null, or `cooldown_until <= decision_time`.

For every eligible candidate, the exact load score is

```text
(active + pending + 1) / weight
```

The implementation compares this rational value with integer cross-multiplication; floating-point rounding cannot affect the result. The `+ 1` accounts for the proposed admission.

Ordering is deterministic and request-scoped. Each eligible candidate receives the key `SHA256(request_id + ":" + candidate_id)`, represented as lowercase hexadecimal; the candidate ID is the secondary key for a theoretical digest tie. With `least_loaded`, all eligible candidates are considered. With `power_of_two`, eligible candidates are first sorted by that key and the considered set is the first `min(choice_count, eligible_candidate_count)` entries. This is deterministic P2C-style sampling: `choice_count` is clipped to the number eligible. The selected candidate has the lowest exact load score in the considered set, with the same request-scoped key breaking equal-score ties.

## Strict decision shape

A successful proposal has this exact shape:

```json
{
  "schema_version": 1,
  "record_type": "goalflow_route_decision",
  "request_id": "run-42-route-1",
  "decision_time": "2026-08-13T08:00:00Z",
  "algorithm": {
    "name": "power_of_two",
    "choice_count": 2
  },
  "status": "proposed",
  "reason": null,
  "eligible_candidate_count": 1,
  "considered_candidate_ids": ["executor-a"],
  "selected_candidate_id": "executor-a"
}
```

The decision repeats the request identity, timestamp, and normalized algorithm. It reports the full eligible count, the deterministically ordered considered IDs, and exactly one selected ID. Output is bounded to 4,096 canonical JSON bytes.

If no candidate is eligible, the same shape is returned with `status` equal to `blocked`, `reason` equal to `NO_ELIGIBLE_CAPACITY`, an eligible count of zero, an empty considered list, and `selected_candidate_id` equal to null. The host must treat this as a blocker; it must not invent a fallback, report the Run as queued, or launch an ineligible candidate.

## Host admission boundary

Candidate load and health are trusted caller-supplied observations, not GoalFlow telemetry. The host must build the request from a fresh host-observed snapshot and must not represent stale, estimated, or unauthenticated values as measured state. GoalFlow validates the shape and applies the stated rules, but cannot prove that the snapshot is current or truthful.

A proposal does not reserve the selected capacity. Another admission can race after the snapshot or decision. Immediately before launch, the host must repeat the same compatibility, enabled/healthy/circuit/cooldown, and concurrency admission checks. If any relevant capacity or health state changed, refresh the snapshot and re-route. Launch only `selected_candidate_id` after that check.

A host may use a single compatible candidate without invoking `route`, but only after the same eligibility and immediate admission checks. In every case, host-native agent creation and dispatch remain outside GoalFlow.
