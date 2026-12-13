# FridgeKeeper

After explicit activation the FastAPI service owns inventory in /data/jobs.db. Obsidian is the mobile UI. CPU PaddleOCR reads packaging. Ollama runs qwen2.5vl:3b for vision and qwen3:4b for interpretation. Run a single API process with its existing persistent data volume. The API, recognition worker and digest scheduler share SQLite.

Use the [production deployment and recovery runbook](RUNBOOK.md) for the ordered commands, consistent online and stopped backups, verification, restore rehearsal, private notifications and rollback boundaries. See the [release audit](RELEASE-AUDIT.md) for evidence and remaining device checks.

## Inventory cutover

Installing the API leaves ownership in vault mode. Automatic intake is disabled until activation. Rehearse on a disposable copy before using real data. The new plugin provides migration controls in vault mode and never writes inventory.json.

1. Pause capture, let LiveSync converge and compare vault copies. Resolve incomplete reviews and outstanding claims before staging. Stop all old plugin writers, including background clients. A claim for an already applied job is safe when the vault includes its applied job ID. An unresolved claim or active worker operation blocks staging. Check the original client and its backups before resolving a claim. Do not dismiss a legacy job to clear a lock because its legacy finish route clears photos.
2. Make an independent offline backup of the vault, settings and server data. Allow space for another full database copy including photos. Upgrade the API first. Keep FRIDGEKEEPER_TOKEN and temporarily set a **different** private FRIDGEKEEPER_IMPORT_TOKEN in the untracked Compose environment. Recreate the API with those variables. The import routes require both the normal bearer token and the X-Import-Token header. Use private HTTPS.
3. Install the plugin assets together. Enter the temporary token on the dashboard. It is held only in the open form. Choose **Back up and preview**. The plugin reads the original bytes of FridgeKeeper/inventory.json. The server validates JSON, IDs, history and metadata, creates a private byte-for-byte backup under /data/backups, and verifies it. For a genuinely new vault only, explicitly choose the empty inventory option. Missing or unsupported IDs require reconciliation. Review counts, similar names, ambiguous dates and historical jobs. No package is merged on import.
4. Choose **Stage and verify**. This rereads the file, checks the preview digest and job snapshot, uses SQLite backup and integrity checks, and imports into inactive tables in one transaction. It compares the complete export with the source including unknown fields and applied job IDs. The original file, jobs and photo payloads remain unchanged. While staged, queue processing, publishing and legacy writes pause. The same source can be previewed again to recover a lost receipt. **Cancel staged import** discards only inactive copies and retains both backups.
5. Review the verified receipt. Choose **Activate server ownership** and confirm explicitly. The server checks the source, staged export, database backup and jobs again. Once active, legacy claim, release, finish, retry, schedule replacement and incompatible upload requests are rejected. Existing applied jobs are excluded, and remaining historical jobs require manual review. Only new submissions accepted in server mode can auto-apply.
6. Remove FRIDGEKEEPER_IMPORT_TOKEN and recreate the API. Check authenticated GET /capabilities for server mode and compare GET /inventory/export with the original before new activity. Upgrade every device. Keep the original file as an archive. LiveSync can continue syncing other vault files. Never run an old writer after activation.

Backups in /data/backups share the server volume. Protect them like the database and keep a separate recovery copy. They can contain labels, inventory and photos. There is no automatic deletion. See [the approved design](SQLITE-PROPOSAL.md) for rationale.

## Capture, review and offline behavior

Capture the front and date label of one package together. Once the server confirms upload, Obsidian can close. The worker performs recognition, evaluates current inventory and commits proposal decisions, changes, persisted questions and job completion together. Interrupted processing resumes on restart. Similar names, repeated image fingerprints, uncertain counts, scans and ambiguous batches stay in Inbox. Matching is heuristic and can miss aliases. Missing optional metadata does not prevent intake. Each accepted package receives a stable ID. Pending storage questions appear in Today.

**Update food** records actions. **Edit food and dates** corrects individual fields. **Undo intake** archives a newly added package only while its initial version is unchanged. Applied job IDs stay recorded. **Restore** reverses archival. Corrections append history. **Remind me later** postpones reminders until tomorrow. Opening, freezing and thawing preserve the independent printed dates. The server interprets legacy fields without rewriting imports. Tracking start is the upload day and added date is the intake day. Neither proves purchase.

Offline, Today and Inventory show the last refreshed device-local summary with a stale warning. It contains names, quantities, storage and reminder summaries. Protect device storage. The cache excludes tokens, photos, notes and OCR. Changing the API or token in settings clears it. Offline uploads and edits are disabled. Refresh after reconnecting. Drafts remain in memory while the dashboard is open. Stale writes return HTTP 409. Compare with the updated item before applying corrections.

### API and recovery

All endpoints use the existing bearer authentication. GET /inventory returns the inventory UUID, revision, server day and versioned cards. GET /inventory/{id} includes history and recognition evidence. GET /clarifications includes package and item questions. POST /inventory/{id}/actions and POST /clarifications/{id}/answer require inventoryId, a unique operation key and an expected version. Reusing an operation key with the same input returns the committed receipt. A changed body is rejected.

POST /jobs accepts a submission UUID, inventoryId, mode and images. The worker uses server inventory. POST /jobs/{id}/resolve requires an attempt and proposal index, plus the current inventory revision for new packages or the selected item's version for matches. Partial decisions survive retries. POST /jobs/{id}/reprocess supports retry or dismissal before any proposal is resolved. The API retains images and results after server-side completion. Monitor disk use. GET /inventory/export is an inventory export. Back up SQLite separately for full job, evidence, operation and question recovery.

## Reminder rules and limits

- A label check starts one day before a best-by, use-by, sell-by or expiration date. Packed and harvested dates are context only. [USDA dating guidance](https://ask.fsis.usda.gov/article/How-long-is-meat-or-poultry-safe-to-use-after-the-sell-by-date) explains the limits of sell-by dates. Follow product-specific instructions. This tool does not assess infant formula or establish safety.
- The [federal cold storage chart](https://www.foodsafety.gov/food-safety-charts/cold-food-storage-charts) assumes refrigeration at 40°F or below. Checks begin at day three for opened deli meats (3–5 days) and cooked leftovers (3–4 days). Other after-opening reminders prompt verification of label instructions. Review the full storage history, especially after temperature changes. [FDA storage guidance](https://www.fda.gov/consumers/consumer-updates/are-you-storing-food-safely) explains why appearance and smell alone cannot establish safety.
- Refrigerated fresh [spinach](https://extension.usu.edu/nutrition/research/spinach) gets a 3–5 day quality estimate and fresh [strawberries](https://extension.usu.edu/archive/berry-good-preservation-tips) a check by day three. These estimates use purchase when supplied or explicitly labeled tracking start. Food may already be older. Other produce needs a label or a supported category.
- Freezer rotation at 30 days and meal planning one day ahead are prompts chosen for convenience. Allow sufficient thawing time for the particular food. Freezing on or before a label date pauses that label prompt while frozen. Unknown or potentially problematic history triggers review. Freezing cannot fix unsafe handling. Refrigerated thawing preserves original opening and cooking clocks, intentionally allowing early checks. Fully thawed foods get an immediate handling check. Snoozing never extends a storage limit.

## Private reminders and iPhone delivery

After activation the scheduler calculates due items directly from current SQLite inventory and pending jobs. It ignores the legacy schedule. One daily digest is sent when there is work, at or after the configured local time. A repeated DST hour shares one date key. A skipped time is caught on the next tick. Immediate handling alerts are optional. Dispatch keys are reserved durably before network I/O. A known rejection releases the reservation for retry. An ambiguous connection failure or crash between reservation and delivery can leave a notification unsent. This favors avoiding duplicate alerts across restarts. Monitor the dashboard and server logs.

Both Compose files accept these optional environment variables in the existing private environment file.

| Variable | Behavior |
| --- | --- |
| FRIDGEKEEPER_NTFY_URL | Full private ntfy topic URL reachable from the API container. Empty disables publishing. |
| FRIDGEKEEPER_NTFY_TOKEN | Separate ntfy publish token, sent only to that endpoint. Use a private authenticated topic and HTTPS. |
| FRIDGEKEEPER_DIGEST_TIME | 09:00 local wall time. A missed digest can run later that day when there is work. |
| FRIDGEKEEPER_DIGEST_ZONE | America/Detroit by default. Controls both inventory calendar days and dispatch time. |
| FRIDGEKEEPER_IMMEDIATE | Set to 1 for new handling checks outside the digest. |

### Opt-in iPhone wake-ups

Publishing and external wake-ups are independently disabled by default. The two API Compose files alone start no ntfy server. For a dedicated instance, include [compose.ntfy.yml](server/compose.ntfy.yml) after the API file. Include [compose.ntfy-ios.yml](server/compose.ntfy-ios.yml) **last** only to opt in to ntfy.sh wake-ups. These examples describe deployment configuration. They do not change Tailscale or provision credentials.

1. Set FRIDGEKEEPER_NTFY_BASE_URL to the exact tailnet HTTPS origin, including any nonstandard port, without a topic or trailing slash. Use a separate Tailscale Serve listener for ntfy forwarding to loopback port 8766. Keep the API listener unchanged. Restrict access with tailnet rules, keep Funnel off and verify the phone and API container can reach the private origin. The server caches messages for 24 hours in its own volume.
2. Start the private service with the chosen Compose files. It denies anonymous access. Use the [ntfy user and access commands](https://docs.ntfy.sh/config/#access-control) inside fridgekeeper-ntfy to create two ordinary users. Grant the publisher write-only access and the phone read-only access to one random, opaque topic. Issue a publisher token. Keep credentials out of URLs, version control and logs.
3. Set FRIDGEKEEPER_NTFY_URL to that **private HTTPS origin plus the topic path** and FRIDGEKEEPER_NTFY_TOKEN to the publisher token. Never use ntfy.sh as the publish destination. Recreate the API with those settings. Subscribe in the iOS app using the same private origin and topic with reader credentials. Allow notifications and ensure Tailscale can connect while locked.
4. To enable timely wake-ups, include the iOS overlay and recreate the ntfy service. To revoke, omit that overlay and recreate the service again. Verify the resolved upstream is empty when disabled. For an existing ntfy instance, configure its own upstream-base-url explicitly. The setting applies to **all** topics on that instance. Prefer a dedicated instance to limit exposure.
5. Test with a synthetic message on cellular, phone locked, Obsidian closed. Confirm anonymous reads and writes fail and that the phone fetches the message through Tailscale. Check a scheduled digest separately. Avoid printing the resolved API Compose environment because it includes secrets.

[ntfy's iOS delivery documentation](https://docs.ntfy.sh/config/#ios-instant-notifications) describes delays of hours without an upstream. With opt-in, ntfy.sh receives a poll request containing a hash of the exact topic URL and a message ID. Timing, source IP and recurring topic activity can be observed. Predictable URLs can be guessed against a hash. The push infrastructure, including Apple, handles wake-up metadata. The actual count-only digest, photos, food names and private credentials stay off the relay. A wake-up does not guarantee delivery if the phone cannot fetch privately, the cache expires or iOS delays background work.

## Recognition

**Reprocess photos** reruns recognition with the stored images and current inventory. A manual fallback retains a prior usable review with a warning. The previous validator warned on nonempty unmatched IDs even with an empty inventory. Distinct agreeing sell-by readings now survive a separate packed label, while shared packed values still require verification.

The interpreter requests a JSON schema first. When there are no named products it can retry once in JSON mode using the same observations. Both requests disable thinking and include `/no_think`. Diagnostics are off by default. Set `FRIDGEKEEPER_LOG_RESPONSE_PREVIEW=1` in Compose for mode, counts, response length and validation diagnostics. Response text and model names are omitted.

Slash dates use US month/day/year order with two-digit years interpreted as 2000–2099. Incomplete or conflicting readings require review. Packed and harvested dates are available as evidence and never automatically fill the reminder date.

## Local development

Use Python 3.10+ and Node 22. From the repository root run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m unittest discover -s tests
node --test
FRIDGEKEEPER_TOKEN=dummy docker compose -f server/compose.fridgekeeper.yml config --quiet
FRIDGEKEEPER_TOKEN=dummy FRIDGEKEEPER_VERSION=test FRIDGEKEEPER_DATA_VOLUME=test-data FRIDGEKEEPER_OCR_VOLUME=test-ocr docker compose -f server/compose.production.yml config --quiet
```

Tests use temporary SQLite, mocked OCR and Ollama, and a simulated Obsidian vault. The local Compose example builds from server/ when invoked on its own. For a disposable stack, set a private FRIDGEKEEPER_TOKEN and use a separate Compose project with an Ollama service reachable as ollama on its default network. Ensure port 8765 is free. First recognition downloads missing OCR models into `/root/.paddlex/official_models`. The image uses Debian’s `fonts-noto-cjk` (SIL OFL 1.1, license in `/usr/share/doc/fonts-noto-cjk/copyright`). PaddleX 3.0.0 reads `PADDLE_PDX_LOCAL_FONT_FILE_PATH` at import for both PingFang and SimFang. Keep the font outside the mounted cache and recheck this setting when upgrading PaddleX. CI tests imports and font loading offline with an empty cache mount.

For manual testing copy the root main.js, manifest.json and styles.css into a test vault under `.obsidian/plugins/fridgekeeper/`. Enable the plugin and configure its API base URL and token. Keep data.json private. To upgrade an existing installation replace only those three files or update through BRAT. Keep the same plugin ID and settings.

## Releases

The root manifest is the version source. Check `git ls-remote --tags origin` and any unpublished builds before choosing a version. Only after approval, push a matching bare numeric tag on the tested commit. A tag push triggers publication automatically.

[Actions](.github/workflows/ci.yml) tests branches, pull requests and numeric tags. A matching tag builds a Linux AMD64 image on a GitHub-hosted runner, checks imports, pushes `ghcr.io/amichie1/fridgekeeper-api:<version>` and creates a GitHub release with the three root assets for BRAT. Grant the workflow package and release write access. Verify both outputs before deployment. Record the image digest and keep the previous image. Existing plugin-only tags may have no GHCR image.

## Production and the private homelab repository

Follow [RUNBOOK.md](RUNBOOK.md). Use the existing project and persistent volume names. After activation, older builds cannot enforce server ownership. Freeze writes and reconcile all later activity before considering rollback. Never use down -v or prune persistent volumes.
