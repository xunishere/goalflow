# GoalFlow release test evidence

Environment: local macOS host. The Python test suite ran offline. Skill/plugin validation used an isolated temporary PyYAML dependency, and the validated plugin was reinstalled from the existing local `personal` marketplace; no migration, model call, credential access, or external-service mutation was performed.

## 2026-08-23 pre-spawn routing integration repair

| Check | Exit | Result |
|---|---:|---|
| Red-first host integration suite | 1 | Before implementation: 7 ordered-contract failures and 2 missing-adapter errors. |
| First focused host integration suite | 0 | 9/9 passed, including real-CLI load flips, blocked/no-spawn, malformed decisions, admission re-observation, protocol mismatch, and impossible-count rejection. |
| Independent review | 1 | Verdict `revise`: re-observation was optional, semantic decision forgery remained possible, and the cross-protocol fingerprint was too broad. |
| Review red tests | 1 | 13 deterministic failures reproduced the missing re-observer, nine impossible proposal variants, and three over-broad protocol classifications. |
| Real packet-shape red test | 1 | A final fixture audit caught the actual object-shaped `required_capabilities` and array-shaped `cooldowns`; the exact fingerprint was corrected before review. |
| Second independent review | 1 | Verdict `revise`: actual failure RoutePlan statuses were not recognized and nested subject values were not fully type-checked. |
| RoutePlan status/type red tests | 1 | Eight failures reproduced five missing authoritative failure statuses and three incorrectly accepted nested types. |
| Adjacent convergence red tests | 1 | Three additional failures caught wrong subject types in the route-codex request itself; neighboring capability, cooldown, role-map, cross-map, digest, and boolean-score cases already failed closed. |
| Third focused host integration suite | 0 | 11/11 passed after complete authoritative status coverage and typed request/RoutePlan nested fingerprints. |
| All load-routing tests | 0 | 116 tests passed in 13.468 s. |
| Full discovery | 0 | 232 tests passed in 52.871 s. |
| Actual foreign-packet replay | 2 | A frozen real request and real `READY` RoutePlan both exited 2 with the constant non-reflecting protocol-mismatch diagnostic. |
| Third independent review | 0 | Verdict `ACCEPT`; no blocker, major, or minor findings, all five immutable inputs matched, and 11/11 focused tests passed. |
| Post-cachebuster full discovery | 0 | 232 tests passed in 53.484 s after the Codex plugin version was refreshed. |
| Plugin reinstall | 0 | Installed and enabled `goalflow@personal` version `0.4.0+codex.20260823074107`; installed routing, skill, and documentation hashes match the source tree. |
| Compile and CLI smoke | 0 | `compileall`, main CLI help, task CLI help, and `git diff --check` passed. |
| Skill validator | 0 | `Skill is valid!` under local Python 3.12 with PyYAML. |
| Plugin validator | 0 | Plugin validation passed under local Python 3.12 with PyYAML. |
| Package dry-run | 0 | `npm pack --dry-run --json` produced a 44-entry package manifest. |

The simulated-host suite proves that a strict GoalFlow capacity request is built, the real CLI decision is independently matched against the complete deterministic eligibility/consideration/winner oracle, every executable proposal is followed by a mandatory admission re-observation, changing load changes the spawned logical target, and any mismatch prevents that simulated spawn. It does not prove native Pi/Codex/Claude spawn interception, authoritative live telemetry, or atomic capacity reservation.

## Final release checks

| Check | Command | Exit | Result |
|---|---|---:|---|
| Full discovery | `python3 -m unittest discover -s tests -q` | 0 | 116 tests in 39.496 s; all passed on the merged `main` tree. |
| Benchmark pass 1 | `PYTHONDONTWRITEBYTECODE=1 python3 benchmarks/run_goalflow_benchmark.py --cases tests/fixtures/efficiency/cases.json --baseline benchmarks/baseline-handoff.json --output <temporary-1>` | 0 | 11/11 cases passed; simple=4, complex=4, deep=3. |
| Benchmark pass 2 | Same command with `<temporary-2>` | 0 | 11/11 cases passed; same structural digest. |
| Raw benchmark byte compare | `cmp -s <temporary-1> <temporary-2>` | 1 | Expected non-identity: only the 11 locally measured `candidate.elapsed_ns.value` fields differed. |
| Structural benchmark compare | elapsed-excluded JSON comparison | 0 | Matrices equal; digest `94c9907d082012b966849f72c788188b011555c21b4a9b71579bb1773ed050eb`. |
| Skill validator, default interpreter | `python3 .../skill-creator/scripts/quick_validate.py skills/goalflow` | 1 | Environment lacked the `yaml` module; no source validation failure was reported. |
| Plugin validator, default interpreter | `python3 .../plugin-creator/scripts/validate_plugin.py .` | 1 | Same missing local dependency. |
| Skill validator, isolated dependency | `PYTHONPATH=<temporary-pyyaml> python3 .../skill-creator/scripts/quick_validate.py skills/goalflow` | 0 | `Skill is valid!` |
| Plugin validator, isolated dependency | `PYTHONPATH=<temporary-pyyaml> python3 .../plugin-creator/scripts/validate_plugin.py .` | 0 | Plugin validation passed. |
| Host manifests and package dry-run | JSON validation plus `npm pack --dry-run --json` | 0 | Codex and Claude Code manifests parsed; the 43-entry npm package assembled successfully. |
| Independent context review | Bounded fresh-context reviewer over exact source digests | 0 | Final verdict `PASS` after legacy compatibility and embedded-carrier boundary fixes. |

## Integrity and packaging

- The merged commit inventory enumerates 62 regular files other than `SHA256SUMS.txt`; the checksum file is byte-sorted, self-excluding, and regenerated after the final merge validation.
- Ignored caches and build outputs are absent from the commit inventory. The packaging tests remain part of the passing 116-test suite.
- No release ZIP was generated for this context-isolation update; deterministic archive claims remain limited to the covered packer tests.

## Accepted remediation evidence

- GF-R01: actual heartbeat substitution and case-fold alias regressions passed; focused suite 36 tests; full discovery exit 0.
- GF-R02: 11 staging/H2/cutover/publication fault barriers passed; focused 55 tests and full 91 tests passed.
- GF-R03: descriptor-only ancestor-link rejection and telemetry/reuse regression passed; focused 58 tests and full 94 tests passed.
- GF-R04: seven focused packaging tests, independent physical-link fixtures, deterministic metadata comparison, and full discovery passed.
- GF-R05: 12 focused efficiency tests passed; 11/11 benchmark cases matched structurally across two runs; full discovery passed 113 tests.
- Context projection update: `control`/`decision`/explicit `evidence` budgets, legacy Run/Result compatibility, metadata-only checkpoint responses, Pi 8 KiB/200-line model-facing truncation, and embedded payload-carrier rejection passed focused tests, full discovery, validators, and independent review.

Passing tests demonstrate the covered offline behavior. They are not proof against a malicious local administrator, untested platform semantics, real-project cutover races, or live model/service behavior.
