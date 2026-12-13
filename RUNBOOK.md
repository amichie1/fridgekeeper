# FridgeKeeper production deployment and recovery

These instructions are for an approved operator during a coordinated maintenance window. No command here was run against production during the audit. Use a trusted Bash session on the Linux Docker host. Never use shell tracing, public paste services, volume pruning or `down -v`. Keep the private environment, snapshots, photographs and vault files outside Git.

## 1. Preconditions and inventory of the existing stack

Use the original AI project directory, Compose project, network and environment file. Have a host copy of the approved release tree (including scripts/sqlite_snapshot.py), Python 3, Docker Compose v2 and a private encrypted backup directory on a separate filesystem. A published numeric GHCR version matching manifest.json and the matching three BRAT assets are required. Authenticate to GHCR with read-only package access if necessary. Confirm the approved image digest independently before deployment. Do not use a development image ID as a registry digest.

Disable plugin auto-updates and pause uploads. Finish reviews or leave them pending, let LiveSync converge, compare inventory files and disable every old writer, including background desktops. Confirm no active recognition or unsaved claims. An expired reservation alone does not prove that its vault write failed. Reconcile appliedJobs and all vault copies. Never dismiss a legacy job to clear a lock because legacy finish can delete its photos.

On the authoritative vault device, save a private copy of the entire FridgeKeeper folder, plugin directory including data.json, and settings. Record the inventory file SHA-256. Keep this independent of LiveSync. Retain the previous API overlay, environment file, image and plugin assets. Verify enough space for two full database copies plus photographs and growth. Keep an encrypted off-host copy.

From the **existing AI project directory**, set absolute paths and the existing API container ID shown by the first command. Replace bracketed values before running. Preserve any additional existing base overlays or custom --env-file options in the helper.

```bash
docker ps --format '{{.ID}} {{.Names}} {{.Image}}'
set -euo pipefail
umask 077
export RELEASE='<absolute approved FridgeKeeper checkout>'
export BACKUPS='<absolute private backup directory>'
export OLD_CID='<existing API container ID>'
export FRIDGEKEEPER_VERSION=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$RELEASE/manifest.json")
PROJECT=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$OLD_CID")
OLD_IMAGE=$(docker inspect -f '{{.Image}}' "$OLD_CID")
docker inspect -f '{{range .Mounts}}{{println .Destination .Type .Name}}{{end}}' "$OLD_CID"
export FRIDGEKEEPER_DATA_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$OLD_CID")
export FRIDGEKEEPER_OCR_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/root/.paddlex"}}{{.Name}}{{end}}{{end}}' "$OLD_CID")
: "${PROJECT:?}" "${FRIDGEKEEPER_VERSION:?}" "${FRIDGEKEEPER_DATA_VOLUME:?}" "${FRIDGEKEEPER_OCR_VOLUME:?}"
test "$PROJECT" != '<no value>'
docker volume inspect "$FRIDGEKEEPER_DATA_VOLUME" "$FRIDGEKEEPER_OCR_VOLUME" >/dev/null
mkdir -p "$BACKUPS"
RUN=$(mktemp -d "$BACKUPS/deploy-XXXXXXXX")
printf '%s\n' "$PROJECT" "$OLD_IMAGE" "$FRIDGEKEEPER_DATA_VOLUME" "$FRIDGEKEEPER_OCR_VOLUME" > "$RUN/original.txt"
docker image save -o "$RUN/previous-image.tar" "$OLD_IMAGE"
```

Stop if the mounts are bind mounts, the project is wrong, the old service is not fridgekeeper-api, or Ollama is unreachable on the shared network. Confirm qwen2.5vl:3b and qwen3:4b are installed. Record the exact previous Compose invocation privately. Preserve the existing FRIDGEKEEPER_TOKEN. Never display the fully resolved Compose environment.

## 2. Consistent backup while running

The helper uses the [SQLite online backup API](https://www.sqlite.org/backup.html) on a separate read-only connection. It includes committed WAL data and excludes uncommitted writes. Copying a live jobs.db alone can [separate it from committed changes](https://sqlite.org/wal.html). Do not copy individual sidecars while writers run. The resulting snapshot is a single closed database with rollback journaling. It contains jobs, photo payloads, authority state and every inventory table present at snapshot time. It does not include the vault, OCR cache, notification server, independent migration archives or later commits.

The following function also works for recurring online backups. Set RELEASE and BACKUPS as above, then pass the running API container ID. Use it before the upgrade and again after activation. During an ordinary backup writes can continue. For an exact cutover point freeze clients and drain workers first. Finish or cancel staging before taking a standalone backup. Use a new directory on every attempt.

```bash
snapshot_api() {
  local cid="$1" dst name
  dst=$(mktemp -d "$BACKUPS/snapshot-XXXXXXXX")
  name=$(basename "$dst").sqlite
  docker exec -i "$cid" python - /data/jobs.db "/tmp/$name" \
    < "$RELEASE/scripts/sqlite_snapshot.py" > "$dst/report.json"
  docker cp "$cid:/tmp/$name" "$dst/jobs.db"
  chmod 600 "$dst/jobs.db"
  python3 "$RELEASE/scripts/sqlite_snapshot.py" "$dst/jobs.db" > "$dst/verified.json"
  cmp "$dst/report.json" "$dst/verified.json"
  (cd "$dst" && sha256sum jobs.db > SHA256SUMS && sha256sum -c SHA256SUMS)
  cat "$dst/verified.json"
  printf 'Verified backup in %s\n' "$dst"
}
snapshot_api "$OLD_CID"
```

Require successful exit, expected authority, revision and counts, identical reports and a passing checksum. The helper runs integrity_check and foreign_key_check. It refuses existing targets, stale destination sidecars and missing jobs tables. A failed copy can leave an incomplete file. Never reuse that path. Copy the entire verified directory to protected independent storage. The temporary container copy persists until container replacement. For recurring backups, after verifying the independent copy, remove only that named temporary file under the site's approved retention policy. Monitor free space.

For an additional cold backup, stop the API after the successful online snapshot and archive **both complete named volumes** with no writers. This also saves migration archives under /data/backups. These one-off read-only containers do not run the API.

```bash
docker stop "$OLD_CID"
for volume in "$FRIDGEKEEPER_DATA_VOLUME" "$FRIDGEKEEPER_OCR_VOLUME"; do
  docker run --rm --network none --entrypoint tar \
    --mount "type=volume,src=$volume,dst=/source,readonly" \
    "$OLD_IMAGE" -C /source -cf - . > "$RUN/$volume.tar"
  tar -tf "$RUN/$volume.tar" >/dev/null
done
(cd "$RUN" && sha256sum *.tar > SHA256SUMS && sha256sum -c SHA256SUMS)
```

If any step fails, stop the rollout. Before changing containers the original API can be resumed with `docker start "$OLD_CID"`. Never start two API workers on one database.

## 3. Deploy the API first

Use new, distinct overlay filenames. Exclude the previous FridgeKeeper overlay. Do not replace the main AI compose file. Keep the original project options and ensure the API shares Ollama's network. Start with publishing disabled. Generate a separate random temporary import credential in a password manager and supply it at the prompt. Persist version and both volume names in the existing private deployment configuration before later unattended restarts.

```bash
install -m 600 "$RELEASE/server/compose.production.yml" ./compose.fk-release.yml
install -m 600 "$RELEASE/server/compose.ntfy.yml" ./compose.fk-ntfy.yml
install -m 600 "$RELEASE/server/compose.ntfy-ios.yml" ./compose.fk-ios.yml
FK_FILES=(-f docker-compose.yml -f compose.fk-release.yml)
fk_compose() { docker compose -p "$PROJECT" "${FK_FILES[@]}" "$@"; }
export FRIDGEKEEPER_NTFY_URL='' FRIDGEKEEPER_NTFY_TOKEN='' FRIDGEKEEPER_IMMEDIATE=0
export FRIDGEKEEPER_DIGEST_ZONE=America/Detroit FRIDGEKEEPER_DIGEST_TIME=09:00
read -rsp 'Temporary import credential: ' FRIDGEKEEPER_IMPORT_TOKEN
printf '\n'
export FRIDGEKEEPER_IMPORT_TOKEN
: "${FRIDGEKEEPER_IMPORT_TOKEN:?}"
fk_compose config --quiet
fk_compose pull fridgekeeper-api
IMAGE="ghcr.io/amichie1/fridgekeeper-api:$FRIDGEKEEPER_VERSION"
docker image inspect -f '{{json .RepoDigests}}' "$IMAGE"
```

Compare the pulled digest with the approved release record. Stop on any mismatch. Confirm existing tailnet HTTPS port 8445 still points to 127.0.0.1:8765. The following checks use the token inside the container without putting it on the command line. Wait for startup before checking health.

```bash
fk_compose up -d --no-deps --no-build fridgekeeper-api
fk_compose ps fridgekeeper-api
CID=$(fk_compose ps -q fridgekeeper-api)
docker inspect -f '{{range .Mounts}}{{println .Destination .Name}}{{end}}' "$CID"
fk_get() {
  fk_compose exec -T fridgekeeper-api python -c '
import os,sys,requests
r=requests.get("http://127.0.0.1:8080"+sys.argv[1],
               headers={"Authorization":"Bearer "+os.environ["API_TOKEN"]},timeout=30)
r.raise_for_status()
sys.stdout.buffer.write(r.content)
' "$1"
}
fk_get /health
fk_get /capabilities
```

Require health ok, original mounts and vault mode for a first migration. If already in server mode, do not reimport. If staged, resume the recorded import or cancel it before any rollback.

## 4. Upgrade one plugin and activate

1. Keep every other client disabled. On the verified vault device install main.js, manifest.json and styles.css together from the matching release, preserving data.json. Reopen Obsidian and verify the existing private API URL and token. The new plugin cannot write the vault.
2. Enter the temporary credential on the dashboard. Choose **Back up and preview**. Do not select empty inventory for an existing vault. Expand **Backup and verification details**. Compare digest with the vault SHA-256, counts, IDs flagged as possible duplicates, uncertain dates and historical jobs. Stop on missing fields, unexpected counts or unresolved locks. Verify the reported backup file under /data/backups.
3. Choose **Stage and verify**. The server pauses mutations and verifies the staged export, the unchanged job payloads and the pre-import SQLite backup. Check verified is true, status staged, and record the import ID and backup names. Compare file hashes below with digest and databaseDigest from the receipt. Save copies off the volume.

```bash
VAULT_COPY='<receipt backup filename>'
DB_COPY='<receipt databaseBackup filename>'
docker cp "$CID:/data/backups/$VAULT_COPY" "$RUN/$VAULT_COPY"
docker cp "$CID:/data/backups/$DB_COPY" "$RUN/$DB_COPY"
sha256sum "$RUN/$VAULT_COPY" "$RUN/$DB_COPY"
python3 "$RELEASE/scripts/sqlite_snapshot.py" "$RUN/$DB_COPY"
fk_get /capabilities
```

4. If any comparison fails, refresh and choose **Cancel staged import**. Reconcile before previewing again. Repeating preview with identical bytes returns the existing receipt. A lost response is never a reason to resubmit photos.
5. With the vault still unchanged, choose **Activate server ownership** and confirm. Keep clients paused. Require server mode and the same inventory UUID. Compare the complete exported inventory with the original, preserving array order, numeric values, unknown fields, history and applied job IDs.

```bash
fk_get /capabilities
fk_get /inventory/export > "$RUN/export.json"
python3 - "$RUN/$VAULT_COPY" "$RUN/export.json" <<'PY'
import json,sys
from decimal import Decimal
def read(path):
    with open(path,encoding="utf-8-sig") as f:
        return json.load(f,parse_float=Decimal)
if read(sys.argv[1]) != read(sys.argv[2]):
    raise SystemExit("Inventory mismatch. Keep writers paused.")
print("Inventory comparison passed")
PY
export FRIDGEKEEPER_IMPORT_TOKEN=''
fk_compose up -d --no-deps --no-build --force-recreate fridgekeeper-api
```

6. Permanently remove the temporary credential from any private configuration. After startup repeat health and capabilities, then `snapshot_api "$(fk_compose ps -q fridgekeeper-api)"`. Verify historical reviews and a photo. Only then upgrade remaining devices to the same plugin assets, preserve settings and re-enable clients. Archive the unchanged vault file. The SQLite server now owns all writes.

## 5. Configure private notifications

Use a dedicated [ntfy server](https://docs.ntfy.sh/config/#access-control). Choose an unused HTTPS port, here 8446, and a random topic. The exact tailnet origin must be reachable from both the phone and API container. Keep Tailscale Funnel off. Restrict [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) access with tailnet policy. Do not disturb existing listeners.

```bash
tailscale serve status
export FRIDGEKEEPER_NTFY_BASE_URL='https://<machine>.<tailnet>.ts.net:8446'
TOPIC=$(openssl rand -hex 24)
printf 'Private topic: %s\n' "$TOPIC"
FK_FILES+=(-f compose.fk-ntfy.yml)
fk_compose config --quiet
fk_compose pull fridgekeeper-ntfy
fk_compose up -d --no-deps fridgekeeper-ntfy
tailscale serve --bg --https=8446 http://127.0.0.1:8766
tailscale serve status
fk_compose exec fridgekeeper-ntfy ntfy user add fk-publisher
fk_compose exec fridgekeeper-ntfy ntfy user add fk-phone
fk_compose exec fridgekeeper-ntfy ntfy access fk-publisher "$TOPIC" write-only
fk_compose exec fridgekeeper-ntfy ntfy access fk-phone "$TOPIC" read-only
fk_compose exec fridgekeeper-ntfy ntfy token add fk-publisher
```

Run account creation once. Use independent passwords and capture the generated publisher token privately. Subscribe in the iOS app with fk-phone and the exact private topic URL. Enable notifications and locked-screen tailnet connectivity. Anonymous GET and POST must return 401 or 403. Confirm publisher reads and phone writes are denied. Stop if any access is too broad.

```bash
export FRIDGEKEEPER_NTFY_URL="$FRIDGEKEEPER_NTFY_BASE_URL/$TOPIC"
curl -sS -o /dev/null -w '%{http_code}\n' "$FRIDGEKEEPER_NTFY_URL/json?poll=1"
curl -sS -o /dev/null -w '%{http_code}\n' -d 'anonymous test' "$FRIDGEKEEPER_NTFY_URL"
read -rsp 'Private publisher token: ' FRIDGEKEEPER_NTFY_TOKEN
printf '\n'
export FRIDGEKEEPER_NTFY_TOKEN
fk_compose config --quiet
fk_compose up -d --no-deps --no-build --force-recreate fridgekeeper-api
fk_compose exec -T fridgekeeper-api python -c 'import reminders; reminders.publish("FridgeKeeper delivery test")'
```

Persist the selected private variables and overlay list in the deployment environment. Keep FRIDGEKEEPER_IMMEDIATE=0 unless urgent alerts are desired. Private-only iOS delivery may take hours. The [optional wake-up](https://docs.ntfy.sh/config/#ios-instant-notifications) reveals a hashed topic URL, message ID, IP and timing to ntfy.sh. Push infrastructure including Apple handles wake-up metadata. The app fetches the count-only body privately. No label text, photos or private credentials belong in the relay. Only after choosing this tradeoff, append the last overlay and recreate ntfy.

```bash
FK_FILES+=(-f compose.fk-ios.yml)
fk_compose config --quiet
fk_compose up -d --no-deps --force-recreate fridgekeeper-ntfy
fk_compose exec -T fridgekeeper-ntfy printenv NTFY_UPSTREAM_BASE_URL
```

To disable, remove the iOS file from the effective Compose file list and recreate ntfy again. Confirm the variable is empty. Repeat the synthetic publish with Obsidian closed, phone locked on cellular and Tailscale connected. Confirm delivery, then verify one scheduled digest at 09:00 Detroit time with a due item. Reopening Obsidian must show a new acknowledged grocery capture just once or a pending clarification. Check the offline banner with networking unavailable. Never treat push receipt as proof of food safety.

## 6. Restore into an isolated new volume

A restore loses changes after the snapshot, including reminder receipts and applied IDs. Freeze users, disable publishing, preserve a fresh snapshot of the current state if readable, and reconcile later captures and notifications before allowing writes. Match the snapshot's software and authority mode. A staged copy requires its matching external migration archives and coordinated recovery. Do not use it as a standalone active backup.

For a server-mode snapshot use the same release, project, helper functions and OCR volume as above. Set SNAP to a verified snapshot directory. Verify the independent checksum and report before stopping the API. Use an entirely new named volume so no stale WAL or rollback journals can be paired with the restored database. The one-off container below runs Python only.

```bash
SNAP='<absolute verified snapshot directory>'
(cd "$SNAP" && sha256sum -c SHA256SUMS)
python3 "$RELEASE/scripts/sqlite_snapshot.py" "$SNAP/jobs.db" | cmp - "$SNAP/report.json"
export FRIDGEKEEPER_NTFY_URL='' FRIDGEKEEPER_IMPORT_TOKEN=''
fk_compose stop fridgekeeper-api
ORIGINAL_VOLUME=$FRIDGEKEEPER_DATA_VOLUME
NEW_VOLUME="fridgekeeper-restore-$(openssl rand -hex 12)"
docker volume create "$NEW_VOLUME"
export FRIDGEKEEPER_DATA_VOLUME=$NEW_VOLUME
fk_compose config --quiet
fk_compose run --rm --no-deps -T -v "$SNAP:/recovery:ro" \
  --entrypoint python fridgekeeper-api - /recovery/jobs.db /data/jobs.db \
  < "$RELEASE/scripts/sqlite_snapshot.py" > "$RUN/restored.json"
python3 - "$SNAP/report.json" "$RUN/restored.json" <<'PY'
import json,sys
a,b = [json.load(open(p)) for p in sys.argv[1:]]
if a["mode"] != "server" or any(a[k] != b[k] for k in ("mode","revision","rows")):
    raise SystemExit("Restore verification failed")
print("Restored mode, revision and row counts match")
PY
```

A SQLite copy can change header bytes. Verify the source checksum before copying and compare logical state afterwards. Confirm the restore target, then persist the new volume name in the private deployment environment. Startup resumes queued and interrupted processing, so keep the API stopped until that is appropriate. Start only the restored instance with `fk_compose up -d --no-deps --no-build --force-recreate fridgekeeper-api`. Recheck mounts, health, authority UUID, inventory, open questions, applied job IDs, a known photo and the notification ledger. Keep the previous volume intact. If verification fails before any new writes, stop the restored API, revert FRIDGEKEEPER_DATA_VOLUME to ORIGINAL_VOLUME and recreate the previous instance. Re-enable notifications only after reconciling sent events.

### Rollback boundaries

- **Vault or staged** — Cancel staging, verify vault mode, stop the new API and restore the previous private overlay, environment, saved image and matching plugin files. Use the original project and volume names. Preserve any newer jobs. If a cold archive is needed, extract it into a fresh empty volume while stopped and verify it before use.
- **Server active** — A plugin or image downgrade alone can create two authorities. Keep all old clients disabled. Prefer a forward fix or restore a matching server-mode snapshot using the procedure above. A return to vault ownership requires a separately verified back-export plus reconciliation of every later event, photo, job and applied ID. There is no automatic reverse migration. Never start legacy software on the active database or overwrite the original vault as a shortcut.
