# GoalFlow AI Orchestration Roadmap

This roadmap defines how GoalFlow can add AI-assisted planning and execution without weakening its deterministic workflow and assurance model. It is a direction of travel, not a delivery-date commitment. The order is governed by safety and acceptance gates: advisory AI comes before bounded execution, and deterministic controls remain authoritative throughout.

For the current runtime and task authority boundaries, see [GoalFlow architecture](architecture.md) and [recoverable task records](task-records.md).

## Operating principles

- Use code, schemas, state machines, hashes, identity proofs, and policy for decisions that can be made deterministically.
- Treat every model output as a versioned, non-authoritative proposal until deterministic validation and any required trusted human approval are complete.
- Bind approval to the exact intent, target, revision, digest, risk, and expiration; approval of prose never authorizes arbitrary commands.
- Separate plan creation, plan approval, and execution start.
- Apply the higher of the deterministic risk floor and the AI-proposed risk. AI cannot lower sensitivity, validation, or approval requirements.
- Fail closed on missing evidence, ambiguous ownership, stale inputs, unavailable safety providers, or changed revisions.
- Preserve append-only evidence and attempts. Recovery creates a new attempt or plan generation rather than rewriting history.

## Decision boundary matrix

| Decision or action | Deterministic | AI proposal | Approved execution | Human only | Boundary |
|---|:---:|:---:|:---:|:---:|---|
| Schema, JSON, Unicode, path, budget, graph, and lifecycle validation | Yes | No | No | No | Invalid inputs fail closed; AI cannot reinterpret them as facts. |
| Root and runtime identity discovery | Yes | No | No | Conflicting candidates | AI receives only a confirmed opaque root handle. |
| Claims, fencing, CAS, idempotency, cursoring, and audit chaining | Yes | Explanation only | Typed acquire, release, or replay | Ambiguous takeover | Staleness is not ownership authority. |
| Task relations, retry, archive, and replan | Eligibility and graph validity | Candidate relation or strategy | Exact typed operation | Scope expansion, purge, or ambiguity | Terminal attempts are never reopened or rewritten. |
| Artifact inventory, DLP, and evidence access | Hashes, sensitivity floor, redaction, access policy | Summary or stricter classification | Approved registration or redacted export | Sensitivity override or raw sensitive export | AI receives policy-approved, bounded evidence only. |
| Risk and evidence assessment | Policy floor, references, and coverage | Semantic assessment | Advisory record publication | Risk acceptance or override | AI assessment never replaces validation or acceptance. |
| Tool, agent, and validator selection | Capability and allowlist checks | Candidate selection | Installed, allowlisted, least-privilege action | New tool or permission grant | No generic command authority is delegated to AI. |
| Validation | Sandbox, allowlist, exit status, and coverage | Validator recommendation | Approved low-risk sandbox run | Network, write, or arbitrary-command override | Validation results remain deterministic evidence. |
| Planning | Scope, graph, budget, and policy validity | Goal/Stage/Run/Task plan | Materialize an approved pending graph | Acceptance of high-risk scope | Creating a plan does not start it. |
| Approval | Proof, expiry, and intent verification | Request and explanation | No | Approve, reject, or revoke | AI-facing tools cannot create an approval grant. |
| Local or remote change | Target, policy, receipts, and stop conditions | Exact runbook | Bounded action after exact approval | Credentials, first high-risk authorization, or emergency override | Every side effect is idempotent and auditable. |
| Migration and recovery | Preflight, journal, and rollback eligibility | Recovery recommendation | Approved staging or exact rebuild | Cutover, rollback, or authority reconciliation | GoalFlow must never create two authorities. |
| Release and autonomy policy | CI and eligibility gates | Triage or policy proposal | No | Release override or expansion of autonomy | A model cannot waive a failed gate. |

When evidence is insufficient, deterministic logic returns `unknown` or `ambiguous`. A conflicting AI proposal is rejected and recorded. Any change to scope, revision, claim, approval, or digest stops execution and requires a new proposal.

## Actions that must not be automated today

GoalFlow must not currently allow AI to:

- submit, simulate, or impersonate trusted human approval;
- take over an ambiguous claim or steal a lock based on a stale heartbeat;
- run arbitrary executables or arguments, bypass a sandbox, or override network and filesystem policy;
- perform unattended repository writes, remote configuration changes, service restarts, credential or certificate operations, migration cutover or rollback, destructive purge, or DLP override;
- expose secrets through prompts, state, artifacts, command arguments, logs, or exports;
- treat an AI-generated assessment as deterministic validation, final acceptance, or permission to release;
- expand an approved scope, permission set, risk ceiling, target list, or autonomy boundary.

If an approval provider, sandbox, DLP control, claim proof, or runtime doctor is unavailable, the capability remains read-only or proposal-only.

## Prioritized backlog

### P0 — Safety foundation and backlog control (15)

All P0 controls are prerequisites for AI side effects.

| ID | Initiative | Intended outcome |
|---|---|---|
| **GF-P0-001** | Lossless legacy migration | Preserve unknown legacy step states; require preview, quarantine, and explicit mappings instead of silently converting them to skipped. |
| **GF-P0-002** | Execution claims, heartbeat, and controlled takeover | Add owner-bound claims, leases, fencing epochs, and CAS so only one claimant can write and ambiguous takeover remains human-controlled. |
| **GF-P0-003** | State–artifact inventory and concurrent observation | Publish bounded, generation-based inventories with hashes and drift/orphan findings; never infer a safe deletion. |
| **GF-P0-004** | Bounded status aggregation and cursor pagination | Provide stable filtering, counts, ordering, snapshot-bound cursors, and explicit cursor-expiry recovery for large task stores. |
| **GF-P0-005** | Idempotency and result replay for every mutation | Bind each operation key to actor, target, revision, intent, and approval, replaying the same receipt without repeating side effects. |
| **GF-P0-006** | Trusted human approval provider | Produce verifiable, expiring grants through a trusted host or identity provider that AI tools cannot invoke or forge. |
| **GF-P0-007** | Validation sandbox and executable allowlist | Run only resolved, allowlisted validators with resource limits, restricted I/O, and reliable process-tree termination. |
| **GF-P0-008** | Byte-level runtime checkpoint CAS | Require both the expected revision and base-byte digest before publishing a new checkpoint. |
| **GF-P0-009** | Complete init-plan validation and transactional publication | Validate schema, identity, target, permissions, and durability before an exact confirmed plan becomes authoritative. |
| **GF-P0-010** | Runtime cutover journal and executable rollback | Journal durable phase intent and receipts, preserve a single authority, and make resume or rollback eligibility machine-verifiable. |
| **GF-P0-011** | Runtime doctor, backup, and rebuild | Diagnose references and corruption, verify content-addressed backups, and stage approval-bound rebuilds without guessing authority. |
| **GF-P0-012** | Strict bounded JSON across the runtime | Share duplicate-key, numeric, Unicode, depth, node, string, and byte limits across all GoalFlow schemas. |
| **GF-P0-013** | DLP, sensitivity, and output/export policy | Combine deterministic scanning with conservative classification, provenance-aware redaction, and approval-gated sensitive access. |
| **GF-P0-014** | Append-only event history | Record proposals, approvals, mutations, execution, and recovery in a verifiable event chain committed with state changes. |
| **GF-P0-015** | Release, upgrade, install, and rollback gates | Add repeatable cross-platform, compatibility, package, provenance, install, upgrade, and rollback checks that cannot be waived by AI. |

### P1 — Recoverable UX and proposal-only AI (15)

P1 makes accumulated work understandable and introduces AI only through advisory objects.

| ID | Initiative | Intended outcome |
|---|---|---|
| **GF-P1-101** | Typed task relationship graph | Represent retry, supersedes, duplicate, depends-on, and parent links without rewriting prior attempts or allowing graph cycles. |
| **GF-P1-102** | Explicit pending, start, pause, and replan lifecycle | Separate registration from execution claims and preserve every approved plan generation and scope change. |
| **GF-P1-103** | Task and Goal archive, restore, retention, and purge | Keep active views focused, restore without reviving authority, and reserve policy-eligible purge for explicit human approval. |
| **GF-P1-104** | Pi typed tools instead of raw argument vectors | Expose narrow, schema-validated operations with root handles, expected revisions, and idempotency keys; keep generic CLI use human-operated. |
| **GF-P1-105** | Reliable root discovery and install preflight | Resolve project, runtime, task root, executable, version, and capabilities deterministically, asking when candidates conflict. |
| **GF-P1-106** | `/goalflow resume` dashboard | Present paged urgent, ambiguous, blocked, failed, pending, and archived work with recovery choices but no implicit mutations. |
| **GF-P1-107** | Pi session/task binding and compaction recovery | Restore a minimal task capsule after compaction without carrying transcripts, secrets, expired approvals, or expired claims. |
| **GF-P1-108** | Subagent handoff contract | Transfer bounded scope, authority, revision, evidence references, and next actions with single-claimant fencing and idempotent acceptance. |
| **GF-P1-109** | Human approval UI | Show deterministic target, diff, evidence, risk, rollback, and expiry, while keeping approval controls inaccessible to AI. |
| **GF-P1-110** | Bounded rendering and auditable full-output access | Replace exposed temporary paths with expiring, paged, redacted output handles and audited sensitive access. |
| **GF-P1-111** | Unified `ai_proposal` object | Standardize advisory authority, subject and input digests, assumptions, confidence, risk, actions, validation, expiry, and supersession. |
| **GF-P1-112** | Blocker and failure root-cause proposals | Separate observed facts from hypotheses, cite evidence, identify missing data, and suggest only policy-allowed probes or recovery options. |
| **GF-P1-113** | Retry, alternative, and replan proposals | Compare bounded recovery strategies with budgets, stop conditions, changed assumptions, and new attempts rather than endless retries. |
| **GF-P1-114** | Evidence summaries and risk classification | Produce traceable summaries while deterministic policy controls references, sensitivity, coverage, and the minimum risk level. |
| **GF-P1-115** | Layered Goal/Stage/Run/Task planning | Propose valid dependency graphs, manifests, acceptance, and rollback; approval can materialize pending records but not start high-risk work. |

### P2 — Evaluated AI capabilities and bounded execution (7)

P2 begins only after its P0/P1 dependencies meet their gates. Execution rolls out from read-only operations and remains approval-bound.

| ID | Initiative | Intended outcome |
|---|---|---|
| **GF-P2-201** | Native semantic assessment | Generate fully covered, evidence-linked advisory assessments that remain separate from deterministic validation and final approval. |
| **GF-P2-202** | Cross-task memory capsules | Publish scoped, expiring, revocable, DLP-clean facts and procedures with source digests; never retain secrets or raw transcripts. |
| **GF-P2-203** | Tool, agent, and validator selection | Recommend only installed allowlisted capabilities and least privilege, with deterministic separation, target, and fallback checks. |
| **GF-P2-204** | Remote change-plan generation | Produce exact prechecks, changes, backups, post-checks, rollback, and stop conditions without exposing credentials or executing the plan. |
| **GF-P2-205** | Restricted AI executor after approval | Advance an exact approved plan through typed actions, receipts, risk ceilings, kill switches, and post-validation without arbitrary commands. |
| **GF-P2-206** | Semantic duplicate-task clustering | Suggest reviewable duplicate clusters from redacted summaries; humans confirm relationships and evidence is never merged automatically. |
| **GF-P2-207** | AI quality evaluation, feedback, and cost budgets | Use independent, repeatable safety, groundedness, utility, and cost gates with shadow/canary rollout and automatic proposal-only fallback. |

### P3 — Deferred autonomy and portfolio capabilities (3)

P3 remains disabled until sustained evidence, independent review, and explicit organizational opt-in justify reconsideration.

| ID | Initiative | Intended outcome |
|---|---|---|
| **GF-P3-301** | Unattended low-risk execution | Consider only proven, template-bound, sandboxed read-only work with a real-time kill switch; never infer permission for destructive actions. |
| **GF-P3-302** | Cross-project portfolio planning | Offer read-only priorities over explicitly approved aggregates while preserving project and tenant isolation for claims, artifacts, and approvals. |
| **GF-P3-303** | Predictive failure and policy optimization | Surface calibrated, non-authoritative predictions only after preregistered evaluation, drift monitoring, privacy review, and sufficient evidence. |

**Coverage:** 40 initiatives: P0 15, P1 15, P2 7, and P3 3.

## Phased implementation order

The phases are dependency-ordered delivery gates, not calendar commitments.

### Phase 0 — Reproducible baseline

Prioritize **GF-P0-015**, **GF-P0-001**, **GF-P0-009**, **GF-P0-012**, and **GF-P0-004**, plus the read-only subset of **GF-P1-104**. The exit gate is repeatable CI and package checks, no writes from malformed migration/init/runtime input, complete cursor traversal, and isolated typed-tool smoke coverage.

### Phase 1 — Recoverable task governance

Build **GF-P0-014**, **GF-P0-002**, **GF-P0-003**, and **GF-P0-005**, then **GF-P1-101–108** and **GF-P1-110**. Introduce archive rather than purge and proposal rather than takeover. The exit gate is single valid ownership, complete inventory findings, mutation receipts and events, safe compaction/handoff recovery, and no implicit status repair.

### Phase 2 — Deterministic execution safety

Complete **GF-P0-008**, **GF-P0-006**, **GF-P1-109**, **GF-P0-007**, **GF-P0-013**, **GF-P0-011**, and **GF-P0-010**, then extend **GF-P0-015** across compatibility and rollback paths. The exit gate proves unforgeable approvals, full process-tree containment, byte-level CAS, DLP containment, restorable backups, and single-authority cutover recovery.

### Phase 3 — Proposal-only AI

Introduce **GF-P1-111–115**, **GF-P2-201**, **GF-P2-206**, and **GF-P2-207** in shadow or proposal-only mode. The exit gate requires evidence-grounded output, deterministic risk floors, stale-proposal invalidation, no secret disclosure, independent evaluation, and no path from assessment to approval.

### Phase 4 — Approved bounded execution

Add **GF-P2-203**, then proposal-only **GF-P2-204**, and roll out **GF-P2-205** from sandboxed local read-only checks to approved remote read-only probes and only then to exact, reversible low-risk writes. Add same-project **GF-P2-202** after DLP and revocation are established. Each expansion requires fault-injection evidence, no duplicated side effects, effective stop conditions, complete post-validation, and automatic fallback to proposal-only.

### Phase 5 — Deferred capabilities

Keep **GF-P3-301–303** off by default. Reconsider them only with sustained quality and safety evidence, trusted isolation, independent review, explicit opt-in, and a tested kill switch. Their inclusion in this roadmap does not authorize implementation or activation.

## Acceptance principles

A roadmap item is acceptable only when its documented safety contract and tests are complete. At minimum:

1. **Deterministic authority:** state transitions, identity, scope, CAS, approval verification, validation results, and policy gates are reproducible and model-independent.
2. **Bounded inputs and outputs:** schemas, traversal, pagination, rendering, resource use, and model context have explicit limits and fail-closed errors.
3. **Traceability:** every model claim cites immutable evidence; every proposal records input, model, and policy digests; every mutation has an event and receipt.
4. **Concurrency and replay safety:** race, crash, stale revision, duplicate request, and ambiguous-owner tests prove no concurrent authority or repeated side effect.
5. **Least privilege and containment:** tools are typed and allowlisted, sandbox policy is enforced, secrets stay behind provider boundaries, and process trees are recoverable.
6. **Human control:** approval is trusted, exact, expiring, non-transferable, and separate from AI; destructive, ambiguous, or autonomy-expanding decisions remain human-only.
7. **Recovery:** failure leaves the previous authority intact or enters a diagnosable incident state with an exact resume or rollback path.
8. **Evaluation before expansion:** AI features begin in shadow/proposal-only mode, meet predefined quality and safety thresholds, and regress automatically to a safer mode.
9. **Compatibility and packaging:** supported hosts and upgrade paths pass isolated package, install, migration, and rollback checks without touching active user stores.
10. **No schedule inference:** priority and phase describe dependency and readiness, not promised dates.
