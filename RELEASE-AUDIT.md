# FridgeKeeper release candidate audit

Audited the local feature/food-lifecycle working tree on 2026-12-13. The root manifest supplies the candidate version. The highest numeric remote tag observed was 0.2.5. No production system or real user inventory was used.

## Decision

No failing local acceptance check remains. **Hold publication until the complete candidate is included in an approved commit.** Required modules, notification overlays, the backup utility and tests were untracked at audit time. Before tagging, compare the committed file list with the working tree, repeat CI on that commit and recheck remote tags. Never add the virtual environment, credentials, photos, backups or databases. No release was made.

Before live cutover, rehearse with the actual deployment network and devices using disposable data. Validate the locked iPhone wake-up path and real recognition with Obsidian closed, compare the migration receipt with an independent vault backup and check disk headroom. The [runbook](RUNBOOK.md) gives the order and stop conditions.

## Evidence

| Area | Result and limits |
| --- | --- |
| Automated suites | 18 Node tests and 38 Python tests passed. FastAPI tests use ASGI requests and temporary SQLite. OCR, Ollama and dispatch are simulated. |
| Linux AMD64 | Fresh untagged Docker build. Final local image ID sha256:00ed6b99995d27cabe8154877f5446c1e20ab69ed1d2c83c5808d256f7289f4a. Offline import of app and PaddleOCR, both font paths and Pillow font load passed with networking disabled and empty data and PaddleX mounts. This ID is local and is not a GHCR digest. The smoke test does not initialize OCR models. |
| Compose | Both standalone files and each with private ntfy alone and private ntfy plus iOS passed config --quiet using dummy values. Resolved loopback binding, deny-all ACL, empty default upstream, opt-in ntfy.sh, default timezone, 09:00 and disabled immediate alerts checked. Live ntfy authentication and APNs were not exercised. |
| Backup and restore | A second connection held uncommitted edits to jobs and inventory during SQLite online backup in both DELETE and WAL modes. Restored into fresh directories, compared the full export and photos, checked sent-event persistence and resumed queued work once. Integrity and foreign key checks passed. Overwriting a destination was rejected. Runbook Bash blocks were syntax checked only. |
| Migration | Exact source backup, staged export and jobs digest checks, activation, replay, stale preview, changed backup, interrupted staging and cancellation covered. Test data included multiple dates, history, provenance, nested extension fields, unknown root metadata and applied IDs. Invalid IDs block import. An approval with a lost legacy finish response remained applied and its photo survived. |
| Authority and recovery | Vault mode and pre-activation submissions stayed manual. Staging paused writes. Legacy claim, release, retry, finish, submission and schedule replacement were refused after activation. Worker crash injection covered scanning, before apply, after item writes before job completion and replay after commit. Concurrent edits, duplicate submissions, mixed proposals and stale undo were exercised. |
| Lifecycle | Corrected two findings. Missing freeze history now keeps thawed items under Needs clarification even if skipped, with handling checks retained. Skipping the cooking date no longer unlocks a thaw suggestion. Tests cover printed-date retention, opening, cooking, freezing, thawing, snoozing and restoration. Reminders cannot establish safety or verify a real cold chain. |
| Notifications | Detroit 09:00 verified on both sides of both DST changes, plus missing and repeated wall-clock times. Known rejection retries, successful sends survive restart and ambiguous delivery retains a reservation. A crash between reservation and send or an uncertain connection failure can lose a notification. Exactly-once external delivery is not guaranteed. |
| Plugin | Offline summary is scoped to the device, vault and server inventory. Tests confirm stale labels, no cached OCR or credentials, no action or upload controls offline, versioned edits and stable request keys. Interface review used code and simulated Obsidian elements, not a physical phone. |

## Why Node went from 19 to 16

The 19-test count was an intermediate working tree, not the previous Git tag. The original eleven test names remain. Ten exercise the frozen legacy writer in tests/legacy-vault.js and one checks the current review screen. The mobile clarification draft test also stayed in Node. The legacy fixture generates input for a live server migration test. It is excluded from the plugin and server image.

Seven scenarios left Node when authority moved. Five lifecycle cases moved to the Lifecycle class in tests/test_sqlite.py, covering legacy freeze and thaw, opening and snooze, spinach, material questions and prior cooking time. Automatic duplicate intake moved to the Server class. The obsolete client schedule publisher test was replaced by server-derived scheduling, privacy and consumption checks. The four new Node cases cover the device cache, byte-preserving import, uncertain request retry and offline rendering. That accounts for 19 minus 7 plus 4 equaling 16.

The audit added two client tests for upload acknowledgment and compact editing with stale drafts. It also strengthened active API coverage of stale and missing matches, invalid changes, metadata preservation, legacy fences, DST, retry uncertainty, live recovery and incomplete handling history. The old ten tests alone would not establish that the new server enforces those guarantees.

## Mobile findings and later improvements

The previous edit panel exposed more than twenty controls at once. Optional storage history, printed dates and package details now expand separately. Technical recognition stages and import JSON are hidden behind plain summaries. Empty match controls and unused Today sections are suppressed. Detailed OCR and history remain available on demand. Check small-screen wrapping, dynamic type, photo selection and keyboard behavior on an actual iPhone before rollout.

Later work can improve human-readable evidence, large inventory selection, retention monitoring for stored photos and backup growth, and reporting of uncertain notification attempts. No new framework or ownership change is needed for these.
