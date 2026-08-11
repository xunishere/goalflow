# GoalFlow structural-efficiency gate

This gate is a deterministic, standard-library-only check for bounded GoalFlow workload fixtures. It measures local harness time and derives structural counts from explicit fixture topology. It does not run an agent, route a live model, inspect quota, or estimate tokens, cost, quality, or external-service latency.

## What the gate decides

Each case declares a stable ID, one of the `simple` / `complex` / `deep` tiers, behavior coverage, exact bounded input fixtures, expected outputs, Goal/Stage/Run topology, a declared agent-profile/effort route, structural and elapsed budgets, assertions, failure signals, a validation method, before/candidate metrics, and provenance.

The gate derives these candidate metrics from the declared plan:

- Run count and manifest input occurrence count;
- semantic total, unique, and repeated bytes, where repeated means bytes after the first occurrence of a content digest;
- canonical control-record bytes for the fixture's Run and signal records;
- discovery/scan count and compact-recovery payload bytes;
- declared profile/effort assignments and derived validation strength;
- local monotonic evaluation time.

Every structural metric is checked against its case budget. The local elapsed measurement is also bounded, but it is excluded from `structural_digest`, so the same inputs produce the same structural digest across machines and executions. A mismatch, incomplete coverage, malformed provenance, fixture hash drift, topology drift, assertion failure, route mismatch, or budget overrun fails closed.

The fixture floor is eight, not a cap. The current coverage-driven set contains eleven cases:

| IDs | Tier | Coverage |
|---|---|---|
| `EFF-01`–`EFF-03`, `EFF-08-L` | simple | Markdown/checksum, VCS-safe packaging policy, read-only review, low route calibration |
| `EFF-04`–`EFF-06`, `EFF-08-M` | complex | immutable reuse, batching, retry/lock separation, medium route calibration |
| `EFF-07`, `EFF-08-H`, `EFF-09` | deep | terminal handoff, high route calibration, dual-control/schema/migration rejection |

`EFF-08-L/M/H` are offline calibration fixtures. Their profile and effort are declared policy expectations, not evidence that one model is faster, cheaper, or higher quality than another. `EFF-09` is a structural fail-closed case; it does not perform or authorize a real migration.

## Provenance and non-claims

All values use one of four provenance labels:

- `measured`: directly counted from controlled manifests or by the local monotonic clock;
- `declared`: supplied by the controlled source or offline fixture;
- `derived`: computed mechanically from named values;
- `unavailable`: absent and intentionally not inferred; its value must be `null`.

Live model quality, quota, cost, token usage, and service latency are always `unavailable`. The harness must never populate those fields. Agent-profile/effort assignments are declared fixture policy, not live model observations.

`benchmarks/baseline-handoff.json` preserves only controlled historical evidence. Its four Run assignments and 213 initially included VCS entries are declared. Its 895,396 manifested semantic bytes are measured from the controlled manifests. Its 666,552 repeated-source bytes are derived using the handoff's stated `166,638 × 4` aggregate-attribution definition. That historical definition differs from the candidate gate's “excess occurrences after the first digest” definition, so those two repeated-byte values must not be presented as a like-for-like improvement. Exact historical elapsed time, unique bytes, manifest file count, control bytes, and compact-recovery bytes remain unavailable.

The controlled case exposed two separate concerns. Excessive or inappropriate profile/effort selection is a routing-policy concern. Repeatedly constructing large isolated Run packets, splitting homogeneous work, and causing a revise Stage through unsafe packaging scope are parent orchestration/packet-construction concerns. The benchmark does not attribute the latter to model capability or parent-context growth.

## Reproducible offline execution

From the plugin root:

```text
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_goalflow_efficiency.py
PYTHONDONTWRITEBYTECODE=1 python3 benchmarks/run_goalflow_benchmark.py \
  --cases tests/fixtures/efficiency/cases.json \
  --baseline benchmarks/baseline-handoff.json \
  --output /tmp/goalflow-benchmark-candidate.json
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

The benchmark output is machine-readable JSON. `status: pass`, full tier/behavior coverage, and zero failed rows are required. `structural_digest` covers deterministic rows while excluding only locally measured elapsed nanoseconds. The output path should be a temporary or explicitly owned path; the runner does not alter the GoalFlow runtime, installed plugin, project history, or migration state.

## Security and validation boundaries

This module is an overhead and fixture-coverage gate, not a replacement for GoalFlow validation. It does not weaken manifest hashes, content-addressed references, secure re-observation, exact writer locks, Run identity, independent validation, assurance, or migration authorization. Packaging and migration cases assert the already implemented fail-closed policies through bounded structural fixtures; their product behavior remains covered by their dedicated modules and tests.

Passing the gate proves only that the declared offline cases are complete, internally consistent, within their declared structural budgets, and free of populated live-performance claims. It does not prove live routing quality, throughput, service availability, cost savings, or comparative model performance.
