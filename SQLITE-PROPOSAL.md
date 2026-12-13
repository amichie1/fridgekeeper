# Proposed SQLite inventory ownership

**Approved design.** This document records the pre-implementation design and estimates. See [the current migration runbook](README.md#inventory-cutover) for the implemented workflow. Installing the API does not activate ownership. The plugin sends original bytes to a private backup on the server. Package questions use the resolve route, undo uses a versioned item action, and optional alerts reserve delivery keys before dispatch.

## Recommendation and current constraints

Use the existing single FastAPI process and local /data/jobs.db volume. Keeping jobs and inventory in one SQLite file lets one short transaction apply recognition, record the job ID and update the questions together. Continue using Python's sqlite3, Pydantic, Compose and the plain root JavaScript plugin. No additional queue, ORM, sync service or shared network database is needed.

Currently server/app.py finishes recognition at review. main.js runs proposals, lifecycle, transition, approval and schedule upload. The server only knows the latest client projection. Its finish endpoint erases payload and result, and its claim mechanism protects a vault write that SQLite cannot commit atomically. An old client can still change its local vault even if a new API refuses its requests. Upgrade or disable all old writers before activation.

## Data and execution

Add tables without rewriting the jobs table. Use explicit schema versioning, foreign keys on each connection and short transactions with bounded busy retries. Keep OCR, Ollama, photo processing and network calls outside write transactions.

| Proposed table | Responsibility |
| --- | --- |
| inventory_state | One inventory UUID, authority mode, schema version, monotonic revision, rules version and preserved unknown vault-level fields |
| inventory_items | Stable ID, item version, archived status and complete JSON document preserving unknown fields, original dates, provenance and legacy history |
| inventory_events | Append-only new transitions with item ID, version, effective local day, UTC event time, operation ID and changed values |
| applied_jobs | Unique job ID, attempt if known, item references and source. Permit legacy IDs with no surviving job row |
| clarifications | Stable question ID, job or item, reason, evidence references, state, answer and originating version |
| operations and imports | Unique request key, input digest, committed outcome, source fingerprint and verification receipt |

Validate ID types without lossy coercion. Reject malformed or colliding IDs during preview. Use unique constraints on job and proposal identity, never on product name. Keep archived records and applied IDs after undo. Preserve historical JSON once and expose it together with subsequent events. Derive summaries from authoritative fields.

1. Accept a submission UUID and photo batch. Ignore client inventory snapshots in server mode. Build recognition context from active SQLite items. Keep original jobs and payloads available. New submissions with the same key and different data fail explicitly.
2. Run the existing recognition pipeline. Inside BEGIN IMMEDIATE, recheck job status and attempt, authority mode, applied IDs and potential matches against the latest inventory. Merge complementary views as one proposal. Route repeated image fingerprints, similar products, unclear counts and uncertain identity to package clarification. Exact request retries are deduplicated. Different photos cannot prove physical identity. Never increment quantity on a guess.
3. Atomically add confident packages, persist material questions and record the outcome. Store per-proposal decisions for mixed batches so manual completion cannot replay accepted rows. Only mark a whole job applied once all proposals are resolved. Missing storage or dates can leave a tracked item pending. Persist unknown and skipped responses. Supersede stale questions when facts change. Restart safely after a crash by checking committed attempts and outcomes. Keep photo deletion a separate, explicit retention decision.
4. Port deterministic rules from main.js to a small Python module with shared JSON fixtures. Compare both implementations before switching. On each action or answer, validate the transition and expected version, append an event, update the item, recompute questions and increment the inventory revision together. Preserve printed dates and pre-freeze history. Use server time in the configured zone for today and explicit user dates for corrections.
5. Compute Today and each reminder tick from a fresh SQLite snapshot, including open reviews, current local day and snoozes. For a household inventory a full active-item scan is simpler than maintaining another schedule. Recheck revision before dispatch and rebuild if it changed. Reuse reminder_sent and preserve prior daily keys. Deduplicate urgent events by item and triggering event. Retry transient failures. An external publish cannot be committed atomically with SQLite, so a lost acknowledgement can still cause duplicate delivery.

## Proposed authenticated API

Keep the current bearer authentication over private HTTPS. Require separate, temporarily enabled import authorization for import and activation. Never put credentials in the vault backup or offline cache.

| Route | Contract |
| --- | --- |
| GET /capabilities | Authority mode, inventory UUID, API and rule versions, import state |
| GET /inventory | Consistent snapshot with item versions, open questions, Today groups, revision and server day. Conditional reads include the day and rule version |
| GET /inventory/{id} | Detail, history and evidence on demand |
| POST /inventory/{id}/actions | Typed lifecycle action or correction, expected item version and idempotency key |
| GET /clarifications and POST /clarifications/{id}/answer | Fetch pending questions and submit an answer, skip or unknown against the originating version |
| POST /jobs and GET /jobs | Keep upload and status paths, add server outcomes, preserve photo and crop reads |
| POST /jobs/{id}/resolve | Explicit new, match, skip or undo decision with attempt, proposal ID and affected item versions |
| POST /imports/preview, POST /imports/commit, GET /imports/{id}, POST /imports/{id}/activate | Separate validation, staged import, verification and authority switch |
| GET /inventory/export | Full lossless snapshot for backup, recovery and reconciliation |

Check operation replay before version checks. The same request returns its original receipt. Reject reused keys with different bodies and stale writes with HTTP 409 and current version. Require expected versions for every affected item. Refetch and show differences before resubmission. After activation reject client schedule replacement, legacy claim, release and finish calls and incompatible uploads. Guard retry and dismissal against applied or partly applied jobs. Never silently fall back to vault ownership on a connection error.

## Explicit migration and recovery

1. Rehearse on disposable copies. Stop capture, disable all client writers, let LiveSync converge and compare copies. Resolve conflicts and in-flight claims manually. Pause worker mutations and notification dispatch at a safe boundary. Record job counts, attempts, statuses and payload/result digests. Take a consistent SQLite backup including committed WAL data using the backup API. Verify it opens and passes integrity checks.
2. Before any import, copy the exact original inventory.json bytes to a new private, timestamped backup outside the live inventory path. Read back and verify SHA-256 and length. Abort on failure. Preserve the untouched original, plugin settings and a separate offline backup. Avoid placing private backups in Git or automatically syncing additional copies through LiveSync.
3. Preview only on explicit request. Validate structure, unique IDs, job references, date provenance, unknown fields, history and archived items. Preserve ambiguous dates as supplied. Report missing IDs, duplicate candidates, outstanding claims and existing server rows. Block conflicts and never auto-merge. Compare all source fields including top-level extensions and appliedJobs.
4. Bind the preview to inventory UUID, exact file digest, schema and expected server revision. Recheck the original file before commit. In one transaction, import into inactive tables and record a unique receipt. A retry returns the same receipt even after a lost response. A changed file requires a new preview. Refuse an unrelated second import into a populated inventory. Do not invoke finish, delete photos, replay old jobs or change the jobs table.
5. Compare the staged export with the source field by field, including IDs, dates, unknown fields, history and applied IDs. Recheck all original job and photo digests. Require explicit activation after verification. Atomically switch authority, invalidate the old reminder projection and fence legacy endpoints. Hold pre-cutover reviews for reconciliation, including already-applied jobs awaiting cleanup. Resume eligible work and verify a closed-client capture through reminder delivery.
6. Before activation, discard only the inactive staging state if necessary and resume the unchanged vault workflow. After activation, freeze writes and export new server changes before recovery. Prefer a forward fix. Reverting to the old plugin requires an explicitly verified back-export plus reconciliation of jobs, photos and applied IDs since cutover. Restoring an old database blindly could lose new captures. Never remove volumes.

## Offline behavior and risks

Store only a device-local, read-only summary keyed by server and inventory UUID, outside LiveSync and plugin settings. Display last successful refresh time and mark stale reminders. Clear on logout or server change. Avoid caching photos, raw OCR or credentials. Allow reading cached cards offline. Disable writes and uploads while unreachable, retain in-memory drafts and retry uncertain requests with their original key. On reconnect fetch fresh versions and resolve conflicts visibly. Do not create a second offline write queue in this phase.

The server becomes essential for writes. Protect the volume, test restores and monitor free space, especially as photo retention grows. A shared bearer token cannot identify individual users. Device labels are diagnostic only. Concurrent writes serialize in SQLite, and recognition mistakes remain possible even with transaction safeguards. Test simultaneous submissions, action races, stale answers, lost responses, restart boundaries, DST, old clients, missing backups and an interrupted import. Retain existing regression tests, mocked recognition, offline PaddleOCR image test and release workflow.

## Estimated effort

For one developer familiar with this repository, allow **9–14 engineering days** including test work and a disposable rehearsal.

| Work | Days |
| --- | --- |
| Additive schema, authenticated API, concurrency and replay handling | 2–3 |
| Python rule parity, automatic intake, questions and reminder integration | 2–3 |
| Plugin API integration, offline cache and conflict UX | 2–3 |
| Backup, import preview, verification, activation and recovery | 2–3 |
| Multi-device, restart and closed-client acceptance testing | 1–2 |

This excludes production rollout, data repair and waiting for physical iPhone delivery tests. Release only after a disposable rehearsal proves a repeat import changes nothing, simultaneous clients cannot overwrite newer state, jobs and photos survive, and recognition through notification works with every Obsidian client closed.
