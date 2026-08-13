# Coverage gaps

## Not exercised in this release Run

- A real migration of project authority, real H1/H2 capture, real stale-writer fencing, or rollback after production cutover.
- Windows reparse-point and Linux filesystem execution; the final suite ran on the local macOS host only.
- Malicious administrator, compromised kernel, network filesystem, storage-controller, power-loss, and filesystem-corruption threat models.
- Live model calls, empirical Terra/Sol quality comparison, live host-capacity snapshots, service latency, quota, price, cost, token accounting, or authenticated telemetry.
- Active-plugin installation, marketplace update, host configuration, hooks, MCP, daemon, queue, scheduler, or production dispatch integration.
- Cryptographic signing, trusted build identity, SBOM generation, dependency vulnerability scanning, fuzzing, load testing, or third-party archive extraction behavior.

## Evidence limitations

- The historical four-Run baseline lacks exact elapsed time, semantic unique bytes, control-record bytes, manifest count, and compact-recovery bytes.
- Historical repeated bytes and candidate deduplicated repeated bytes have different definitions and cannot be compared as before/after savings.
- Local benchmark elapsed nanoseconds vary per run and are excluded from the structural digest; they are not service latency.
- Code-line coordinates were not independently regenerated because the bounded release authorization allowed runtime-tree access only for offline execution, validation, checksum inventory, and packaging. Accepted Run results provide change-path and behavior attribution.

## Covered structural behaviors

The 11-case corpus covers simple=4, complex=4, deep=3 and the required behavior union: compact terminal handoff, dual-control fail-closed, homogeneous batch, immutable input reuse, Markdown checksum, read-only review, retry lock coordination, low/medium/high route calibration, and VCS-safe packaging. This is structural coverage, not live model or production-migration evidence.
