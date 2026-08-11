# Session isolation for document and image artifacts

Use this protocol with [parent-context.md](parent-context.md) for every direct content operation on a document or image, regardless of file size, page count, operation count, or apparent simplicity. Documents include word-processing files, PDFs, presentations, spreadsheets, rendered pages, and previews. Image operations include viewing, generation, editing, screenshots, rendering, OCR, comparison, extraction, and visual verification.

## Enforce the parent/leaf boundary

- Keep the parent in the orchestration role. It may register an artifact, prepare a Manifest, dispatch a leaf, consume a bounded Result, and present the accepted output locator.
- Run every direct document or image content operation in a host-native leaf agent. Use an Executor for mutation, a Reviewer for read-only content or visual inspection, and the assurance flow for validation.
- Apply this boundary even to one small image or one simple document edit. Metadata-only registration and routing are not content operations.
- Never fall back to direct parent processing because the artifact appears small or the requested operation appears quick.

If the host injects a user attachment into the parent before GoalFlow can route it, treat that first exposure as a host limitation. Register the attachment and do not view, decode, OCR, copy, resend, or otherwise re-ingest it in the parent.

## Register the artifact without loading it

Let the existing host session, task store, or declared Run artifact root retain the payload. GoalFlow keeps only its existing Manifest/input binding and bounded control records; do not invent a second session registry or store binary content in `state.json`. A host locator must be an opaque bounded identifier, not a `data:`/`blob:` URI, base64 payload, copied body, or payload-bearing query string.

The parent may retain only:

- Goal, Stage, Run, and producing-agent identity;
- a project-relative path, host resource locator, or artifact reference;
- content hash, byte count, media type, optional dimensions or page count, and revision;
- operation status, constraints, acceptance checks, and a short Result summary.

Do not place document bodies, rendered pages, image bytes, base64 data, image-content tool outputs, full OCR text, raw logs, full diffs, or agent transcripts in the parent packet or Result.

## Dispatch a task-local leaf

Give the leaf only its Manifest capsule and exact artifact reference. The universal fresh-context, bounded-return, and no-replay rules are defined in [parent-context.md](parent-context.md). The leaf may load the artifact and use the content tools needed for the Run.

Store generated files, intermediate renders, detailed observations, and machine logs in the declared artifact root. A leaf must not re-delegate. When scopes must be split, the parent creates non-overlapping Runs with exact artifact subsets.

## Return references, not pixels

Return the preselected bounded GoalFlow Run Result and artifact paths or digests. Use `control` for ordinary routing, `decision` for a bounded defect/recommendation list needed by the parent, and explicit `evidence` only for one named verification decision. Even `evidence` must not return an image block, embedded document, page render, full extracted text, or second complete report to the parent.

When the parent needs more after a smaller projection, dispatch a new read-only Reviewer leaf over the immutable artifact locator and request only the missing structured evidence. This is an escalation of projection, not permission for the parent to view or decode the artifact.

Run required review or validation in a separate leaf context against the declared artifact references. The parent consumes the bounded decision record and must not reopen the artifact for its own verification.

If no suitable leaf slot is available, wait, recover into a new bounded host task or session, or report the blocker. Never process the document or image directly in the parent.

## Recover without replaying payloads

Recovery carries only Run identities, revisions, blockers, accepted artifact references, and one next action. Resume from the Manifest and artifact root, or create a new Run when the prior attempt is terminal. Never replay document bodies, images, renders, or leaf transcripts into the recovered parent.
