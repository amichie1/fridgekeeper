# FridgeKeeper

Obsidian owns the inventory in `FridgeKeeper/inventory.json`. The API queues photos and inventory snapshots in SQLite for review. CPU PaddleOCR reads packaging. Ollama runs `qwen2.5vl:3b` for vision and difficult labels and `qwen3:4b` for interpretation. Dates are reminders. Check every reading and product match.

See the [0.2.2 review](AUDIT.md) for changes, compatibility and outstanding hardware checks.

## Recognition and recovery

Upgrade the API before the plugin. Approval reserves the current attempt before writing to the vault. If cleanup fails, wait two minutes and use **Finish saved job** in the vault that recorded the approval. A reservation blocks reprocessing and repeat approval even after that wait. If a client crashed before saving, verify all vault copies and stop the original client before dismissing and resubmitting the photos.

In the Inbox, **Reprocess photos** reruns recognition with the stored images and original inventory snapshot. It replaces the review and discards unsaved edits after confirmation. If interpretation produces only a manual fallback, a prior usable review is retained with a warning. Refresh keeps edits for the same dashboard and attempt while the matched vault item remains unchanged. Approval and dismissal clear the stored photos. Check matches against the current vault before approving.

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
```

Tests use temporary SQLite, mocked OCR and Ollama, and a simulated Obsidian vault. The local Compose example builds from server/ when invoked on its own. For a disposable stack, set a private FRIDGEKEEPER_TOKEN and use a separate Compose project with an Ollama service reachable as ollama on its default network. Ensure port 8765 is free. First recognition downloads missing OCR models into `/root/.paddlex/official_models`. The image uses Debian’s `fonts-noto-cjk` (SIL OFL 1.1, license in `/usr/share/doc/fonts-noto-cjk/copyright`). PaddleX 3.0.0 reads `PADDLE_PDX_LOCAL_FONT_FILE_PATH` at import for both PingFang and SimFang. Keep the font outside the mounted cache and recheck this setting when upgrading PaddleX. CI tests imports and font loading offline with an empty cache mount.

For manual testing copy the root main.js, manifest.json and styles.css into a test vault under `.obsidian/plugins/fridgekeeper/`. Enable the plugin and configure its API base URL and token. Keep data.json private. To upgrade an existing installation replace only those three files or update through BRAT. Keep the same plugin ID and settings.

## Releases

The root manifest is the version source. Check `git ls-remote --tags origin` and any unpublished builds before choosing a version. Only after approval, push a matching bare numeric tag on the tested commit. A tag push triggers publication automatically.

[Actions](.github/workflows/ci.yml) tests branches, pull requests and numeric tags. A matching tag builds a Linux AMD64 image on a GitHub-hosted runner, checks imports, pushes `ghcr.io/amichie1/fridgekeeper-api:<version>` and creates a GitHub release with the three root assets for BRAT. Grant the workflow package and release write access. Verify both outputs before deployment. Record the image digest and keep the previous image. Existing plugin-only tags may have no GHCR image.

## Production and the private homelab repository

Copy [compose.production.yml](server/compose.production.yml) into the private AI stack beside docker-compose.yml. Replace the previous FridgeKeeper overlay in the command. Keep the existing Compose project name, working directory and network shared with ollama. If Ollama uses a custom network, attach fridgekeeper-api to that same network. The API uses http://ollama:11434 and needs no GPU reservation. Keep both models available on the Ollama host.

1. Record the running container's image ID, exact volume names and project name. Preserve the previous overlay and tag the existing local image for rollback if it has no published equivalent. Check mounts with `docker inspect --format '{{range .Mounts}}{{println .Destination .Name}}{{end}}' CONTAINER` using the current API container name. Stop only the old API for a consistent backup of both volumes, including /data/jobs.db and any SQLite sidecars. Back up the vault inventory, plugin files and settings separately. Never run two workers against the same database.
2. Keep the existing FRIDGEKEEPER_TOKEN in an untracked .env. Set FRIDGEKEEPER_DATA_VOLUME to the existing /data volume name and FRIDGEKEEPER_OCR_VOLUME to the existing /root/.paddlex volume name. Verify both with docker volume inspect. Set FRIDGEKEEPER_VERSION to an available numeric image tag. The private repo can track the version in its deploy script by exporting it before Compose runs. Keep tokens, backups, photos and databases out of Git. For private packages authenticate Docker to ghcr.io with read-only package access.
3. From the original AI project directory run the following commands with the original project options, including -p if previously used.

```sh
fridge_compose() {
  docker compose -f docker-compose.yml -f compose.production.yml "$@"
}
fridge_compose config --quiet
fridge_compose pull fridgekeeper-api
fridge_compose up -d --no-deps --no-build fridgekeeper-api
fridge_compose ps fridgekeeper-api
```

4. Verify authenticated GET /health returns {"ok":true} on http://127.0.0.1:8765 using the existing Bearer token. Keep Tailscale Serve forwarding private HTTPS on 8445 to this loopback port. Use the existing HTTPS base URL in Obsidian. Confirm saved jobs, inventory and settings before approving anything. Interrupted jobs resume at startup. Use Retry for failed jobs. After a failed finish request, retry approval on the same synced vault.

### Rollback

Restore the previous version variable and repeat pull and up for the API only. For the first migration back to a local image, use its saved tag in the overlay's image field and skip pull. Preserve both mount names and the same project. Restore the previous three plugin files together and reload Obsidian. The stage column is additive. Leave the database and inventory in place and verify jobs and health again. Never use down -v or prune volumes. Rolling back code does not reverse approved edits or recover dismissed photos.
