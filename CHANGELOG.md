# GoalFlow remediation changelog

## Unreleased — pre-spawn routing integration repair (2026-08-23)

- Made the shared host workflow distinguish model/role RoutePlans from GoalFlow capacity requests and require a separate fresh capacity snapshot before native creation.
- Required a mandatory immediate host-admission re-observation for every executable proposal and selected-candidate-only native creation; an omitted re-observer, changed snapshot, or unaddressable candidate now fails closed by contract.
- Independently verify the complete deterministic eligibility, considered-set, and winner decision before simulated native creation, rejecting forged disabled, unhealthy, saturated, incompatible, cooling, or non-winning candidates.
- Added a targeted, non-reflecting protocol-mismatch diagnostic gated by exact, typed `route-codex-subagents` request and RoutePlan fingerprints, including all authoritative success/failure statuses and nested subject/role consistency.
- Replaced phrase-only confidence with real-CLI simulated-host tests covering load-driven target flips, route-before-spawn ordering, malformed or impossible decisions, blocked capacity, admission races, and no-spawn failure behavior.
- Kept the boundary honest: GoalFlow still does not intercept native spawn, discover telemetry, reserve capacity, or claim production dispatch integration.

## Unreleased — capacity-aware route proposal (2026-08-13)

- Integrated the strict `goalflow route --request <file>` proposal into the host-facing skill workflow for multi-candidate leaf selection.
- Documented the request/decision schemas, eligibility and exact weighted-load rules, deterministic request-scoped ordering, blocked result, and admission-race boundary.
- Failed closed on route timestamps beyond six fractional digits and escaped route path/parser diagnostics as bounded single-line text.
- Kept routing pure: GoalFlow does not discover telemetry, reserve capacity, mutate health, queue, schedule, create agents, or dispatch work.

## Unreleased — bounded parent-context projections (2026-08-11)

- Added pre-dispatch `control` (2 KiB default), `decision` (8 KiB), and explicit `evidence` (16 KiB) Run Result profiles.
- Kept full reports in artifacts; checkpoint responses expose only immutable Result locator, digest, byte count, and selected profile.
- Preserved legacy Run/Result validation, including Results with up to 100 checks.
- Enforced leaf-only document/image content operations and rejected common embedded data/blob/Base64/Base64URL/image-markup/fenced payload carriers.
- Capped Pi model-facing GoalFlow task output at 8 KiB/200 lines while retaining truncated full output by locator.

Release: `0.4.0-codex.20260730100941-remediated`
Prepared: 2026-08-05 (Asia/Shanghai)

This release aggregates only changes independently accepted in GF-R01 through GF-R05. The bounded release Run did not modify implementation or test code.

## Accepted changes

- GF-R01 — `scripts/goalflow_tasks.py`, `tests/test_goalflow_tasks.py`: replaced caller-path task access with descriptor-based, no-follow traversal; rejected active and incident migration-binding case-fold aliases; retained fail-closed directory durability behavior. The accepted review exercised the actual heartbeat substitution path, alias fixtures, a 36-test focused suite, and full discovery.
- GF-R02 — `scripts/goalflow.py`, `tests/test_goalflow.py`, `skills/goalflow/references/migration.md`: bound migration reads and staged copies to path, bytes, SHA-256, device, inode, size, and `mtime_ns`; added durable preparation and recovery behavior around H2/publication barriers. Eleven fault barriers were accepted, with rollback before durable publication and idempotent retry after durable publication.
- GF-R03 — `scripts/goalflow.py`, `tests/test_goalflow.py`: added bounded provenance-tagged Run telemetry and content-addressed immutable input reuse. Reuse rejects malformed, missing, drifted, aliased, or ancestor-linked references before dereference. Telemetry excludes prompts, reasoning, raw logs, and secrets and does not bypass the separate 16 KiB Result limit.
- GF-R04 — `scripts/goalflow_pack.py`, `tests/test_goalflow_pack.py`, `skills/goalflow/references/packaging.md`, `README.md`: added deterministic ZIP packaging with fixed metadata and default VCS/cache/build/control/secret exclusion. Links, reparse points, hard-link aliases, special files, unsafe components, case-fold aliases, unsafe roots, and linked source/output ancestors fail closed.
- GF-R05 — `scripts/goalflow_efficiency.py`, `tests/test_goalflow_efficiency.py`, `tests/fixtures/efficiency/cases.json`, `benchmarks/run_goalflow_benchmark.py`, `benchmarks/baseline-handoff.json`, `skills/goalflow/references/efficiency.md`: added an offline structural overhead gate, 11 stable tiered cases, immutable fixture hashes, explicit metric provenance, and a reproducible structural digest.

## Compatibility and security impact

- Existing legacy history is not rewritten. Real cutover remains separately authorized and quiescence-gated.
- The normal GoalFlow v2 and assurance-v2 paths retain revision, content-addressing, independent validation, identity, lock, and hash gates.
- Unknown schema, drift, ambiguous authority, unsafe paths, or unproved migration state continue to fail closed.
- No router skill, active plugin, marketplace entry, host configuration, model setting, hook, MCP server, credential, or external service was changed.

Exact code-line coordinates were not regenerated in this release Run because its runtime-tree authorization was restricted to offline tests, validators, checksums, and the accepted packer. Change attribution above is to the accepted GF-R01–GF-R05 review records and named source/test paths.
