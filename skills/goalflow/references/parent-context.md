# Parent context protocol

Use this protocol for every Goal, Stage, Run, recoverable task, and delegated leaf. It controls GoalFlow-created context; it cannot remove host-supplied system/developer instructions, tool schemas, skill metadata, current conversation history, or an attachment already injected by the host.

## Keep one context capsule

The parent is an orchestrator. Retain only:

- Goal/Stage/Run/task identities and current revisions;
- immutable input, Result, and artifact locators with hashes and byte counts;
- the current objective, authority, constraints, acceptance checks, Result profile, decision codes, blockers, and one next action;
- a short canonical Result statement for a fact that is not already represented by an identity or digest.

Do not retain prompts, transcripts, prior narrative summaries, copied source or artifact text, document bodies, XML/JSON dumps, full diffs, formula or reference inventories, raw logs, screenshots, renders, or complete tool/agent reports. Store detail in the declared artifact root and return its locator and digest. A digest or stable identity already present in the capsule replaces repeated prose; do not restate an unchanged fact in plans, status updates, recovery, and final handoff.

## Select one Result projection

Choose the parent-facing Result profile before dispatching the leaf:

| Profile | Maximum canonical Result | Use |
|---|---:|---|
| `control` | 2 KiB | Default status, identities, counts, locators, blockers, and next action |
| `decision` | 8 KiB | Structured findings needed for an immediate parent decision |
| `evidence` | 16 KiB | Explicit, one-time bounded evidence needed for verification |

No profile permits document/image payloads, transcripts, raw logs, full diffs, complete extracted text, or complete reports. Put those in a Run artifact. The CLI rejects known embedded carriers (`data:`, `blob:`, Base64/Base64URL markers or long tokens, image markup, and fenced blocks); because arbitrary prose cannot be classified perfectly, the leaf contract still forbids copied source text and each item remains short. `evidence` expands the number of structured findings/references, not the permitted length of one excerpt. If the parent later needs more than the selected profile, create a new bounded read-only leaf over the immutable artifact locator and request the narrowest sufficient projection. Do not reopen the raw artifact in the parent. Consume an `evidence` projection once for the named decision; retain its digest and decision code, not a narrative copy, in later task state or recovery.

## Bound every read and return

- Request counts, hashes, status codes, exact matches, or short scoped excerpts. Never ask a parent-facing tool to dump an entire file, object, report, log, XML tree, or completed-agent response.
- Route semantic reading, comparison, diagnosis, extraction, and implementation to a task-local leaf whenever the content itself is not required for the parent's next orchestration decision.
- Create each leaf with a fresh or explicitly bounded fork. Pass its Manifest capsule, not the parent transcript. If the host cannot avoid copying full history, fail closed or keep the operation in a new bounded host task; do not silently inherit it.
- A leaf writes detailed findings and machine output to artifacts. Its parent-facing Result is single-line per item, non-repetitive, and within the preselected profile. `control` is metadata-oriented; `decision` and `evidence` may contain only the bounded structured material required for the named decision.
- Use compact cursor/status waits. Consume a terminal Result once, retain its immutable reference/digest, and never fetch or replay the same complete report again.

## Save and recover without narrative accumulation

Task state is a control record, not memory storage. New summaries, notes, blockers, errors, and artifact descriptions are short single-line replacements for current state; they do not append journal prose or copy user/source content. Keep historical detail in artifacts.

Use the default compact `recover` view after interruption. Restore only the returned capsule and named immutable references. Do not merge old summaries, tool output, leaf reports, or earlier compressed conversation text into the new parent. Request accepted output metadata only when needed for handoff, page it with the bound view digest, and do not cache prior pages in the planning context.

For document and image content, also apply [artifact-context.md](artifact-context.md).
