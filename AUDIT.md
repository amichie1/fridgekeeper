# Review of the imported 0.2.2 files

Compared the five modified files with the original working-tree base before editing. The root plugin still identified itself as 0.1.0, while plugin/manifest.json moved from 0.2.1 to 0.2.2. Remote numeric tags ended at 0.2.1. The local candidate is 0.2.3 to distinguish it from the supplied build.

## What changed

- PaddleOCR and the Qwen2.5-VL default were already in the backend. The import loads Paddle lazily, keeps extracting text after four date crops, and records failed readings separately. Two agreeing parsed readings can supply a date. Conflicts remain available for manual selection.
- The API now requests Qwen3 JSON with thinking disabled, asks Ollama to unload the other model between phases, records processing stages, and falls back to manual review on interpretation failures. Unloading is best effort. A failed job now needs manual retry. Startup adds a nullable stage and requeues interrupted processing.
- The dashboard adds stages, date choices, brand and package size. The imported Compose file fixes the missing volume list marker. Its build directory still assumed the old deployment layout.

## Findings addressed in the candidate

- The old editor blanked retained printed dates when evidence was absent. Assigning a whole proposal also overwrote existing metadata with blanks or stale values. Review now starts with populated vault values, shows differing suggestions and protects unchanged fields when saving. A removed match blocks approval.
- Independent read and write operations could lose concurrent changes. Vault.process now updates the latest contents and records the job ID with its items before calling finish. The local queue also serializes first creation. Invalid inventory IDs block mutations. An empty selection cannot finish a job by accident.
- One malformed AI entry could discard its valid neighbors. Nested values reached text inputs. The backend now filters individual entries and fields, checks references, and preserves manual review. Check warnings for skipped items and unmatched proposals.
- The root plugin files replace both old layouts. Compose examples separate local builds from published images. The production example requires external volumes.

## Remaining checks

Run a disposable Obsidian vault and a non-production stack through upload, review, finish and restart before rollout. Check BRAT installation and mobile editing. Test real OCR model downloads, Ollama unloading, latency and peak VRAM on comparable hardware. CI mocks recognition and does not measure GPU fit. The release smoke test imports dependencies without initializing OCR. Python dependencies are only partly pinned.

Vault updates do not coordinate offline writes from separate devices. Review on one synced device at a time. Date buttons span all photos in a job. Verify the product association and the date. Finished and dismissed jobs retain their IDs but the existing finish endpoint clears payload and result. Backups remain necessary.
