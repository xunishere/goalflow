# GoalFlow release test evidence

Environment: local macOS host. The Python test suite ran offline. Skill/plugin validation used an isolated temporary PyYAML dependency, and the validated plugin was reinstalled from the existing local `personal` marketplace; no migration, model call, credential access, or external-service mutation was performed.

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
