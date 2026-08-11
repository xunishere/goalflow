# Remaining risks

## Security and platform

- No-follow descriptor traversal and reparse checks reduce common substitution races but are not isolation from a malicious local administrator or kernel-level attacker.
- Safe reads and packaging fail closed when required platform primitives such as `O_NOFOLLOW` are unavailable. Cross-platform behavior was not executed on Windows or Linux in this release Run.
- GoalFlow detects stale-writer and H2 drift but cannot forcibly fence an external writer. A post-H2 stale write remains an incident requiring human control.
- Local actor names and separation fields remain `self_attested_unverified`; they are not certified identities without a trusted host identity mechanism.

## Migration and compatibility

- No real legacy project migration was authorized or executed. Fixture and fault-injection success does not establish real-project quiescence, ownership, or cutover safety.
- Unknown legacy schemas and unbound dual-control-plane states intentionally fail closed. A project owner may still need to choose explicit migration versus a narrowly versioned compatibility reader.
- Rollback after durable publication can discard valid post-cutover history unless separately planned and authorized.

## Metrics and routing

- Live model quality, quota, cost, token use, and service latency are unavailable and remain null. No Terra/Sol quality or cost ranking was measured; Spark remains `DISABLED_UNPROVEN`.
- The historical baseline's `semantic_repeated_bytes=666552` uses four-attribution semantics (`166638 × 4`). Candidate reuse uses duplicate occurrences after the first digest. Those measures are intentionally non-comparable.
- Historical exact elapsed time, semantic unique bytes, control-record bytes, manifest count, and compact recovery bytes were not persisted. The benchmark must not infer them.
- Benchmark route assignments are declared fixtures for structural gate coverage, not live empirical routing results. The installed route skill is outside this ZIP and was not modified.

## Release assurance

- Offline tests and validators cover named fixtures and invariants, not all filesystem implementations, crash models, archive consumers, or hostile concurrency.
- Deterministic ZIP equality and SHA-256 integrity support reproducibility and tamper detection; they do not provide authenticity, signing, provenance from a trusted builder, or vulnerability-free code.
