# Cold storage — operator runbook

**Purpose:** How to build, deploy, and operate the cold storage stack.
For the design rationale see [`design.md`](design.md). For how new data is
ingested see [`../reference/image_ingestion_protocol.md`](../reference/image_ingestion_protocol.md).

---

## Storage modes

Two modes, set by `[storage].mode` in the stack-root `config.toml`: `legacy`
(Orthanc indexes loose DICOMs under `dicom_data_root`) and `cold_path_cache`
(current production — `*.tar.zst` archives on the configured archive volumes
([`archive_volumes.md`](archive_volumes.md)) are
canonical; requires the patched Orthanc image). Full comparison and the retired
`cold_cache` history live in [`design.md`](design.md) §Storage modes and
§Migration history.

---

## Live status

Migration from `legacy` to `cold_path_cache` is complete and validated
end-to-end in OHIF. Steady state (as of 2026-07-08):

- `config.toml` `[storage].mode = "cold_path_cache"`.
- Depends on the `ssc-orthanc:patched-indexer` image with
  `"Indexer": { "RemoveMissingFiles": false }` in `orthanc.json`.
- Archive coverage and warm/index counts are **not hardcoded here** — they move
  with every ingestion run. Read them live:

```bash
# psql endpoint + credentials from .env (never rely on libpq's localhost:5432 default)
set -a; . .env; set +a
export PGHOST="$DB_HOST" PGPORT="$DB_PORT" PGUSER="$DB_USER" PGPASSWORD="$DB_PASSWORD"

# Archive coverage (archived vs total series)
psql -d stanford-stroke -c "
  SELECT COUNT(*) FILTER (WHERE dicom_archive_relpath IS NOT NULL) AS archived,
         COUNT(*) AS total FROM image_series;"

# Currently-hot series (warm working set)
psql -d stanford-stroke -c "
  SELECT COUNT(*) FROM series_cache_state WHERE status = 'hot';"

# Orthanc's view of the index (series / studies / instances / disk)
curl -s -u "${ORTHANC_ADMIN_USER}:${ORTHANC_ADMIN_PASSWORD}" \
  http://localhost:8042/statistics | python3 -m json.tool
```

There is no separate loose-DICOM backup once cleanup has run: the archives on
the archive volumes are canonical (a pre-migration loose-tree copy is not retained).

---

## Prerequisites for `cold_path_cache`

1. **Custom Orthanc image built:** `ssc-orthanc:patched-indexer` must exist
   on the host. See §Build the patched Orthanc image below.
2. **`orthanc.json`** has `"Indexer": { "RemoveMissingFiles": false }` inside
   the `Indexer` block.
3. **`docker-compose.yml`** uses `image: ssc-orthanc:patched-indexer`.
4. **Orthanc has indexed the complete legacy tree at least once** — so every
   `dicom_dir_path` in `image_series` is present in Orthanc's main DB. This
   is true after the first `docker compose up -d` with all files on disk.
5. **Archives exist** for every series that will be served cold. Run
   `scripts/cold_storage/archive_all_series.py` (see below) and verify
   `dicom_archive_relpath` is populated for all rows.

---

## Build the patched Orthanc image

```bash
cd orthanc-indexer-patched          # from the checkout root
docker build -t ssc-orthanc:patched-indexer .
```

Build takes 1–2 minutes. Output image is ~750 MB.

Verify the patch is compiled in:

```bash
docker run --rm --entrypoint /bin/sh ssc-orthanc:patched-indexer -c \
  "strings /usr/share/orthanc/plugins/libOrthancIndexer.so | grep RemoveMissingFiles"
```

Should print `RemoveMissingFiles` and the startup banner strings.

See [`../../orthanc-indexer-patched/README.md`](../../orthanc-indexer-patched/README.md)
for the full rationale and ABI notes (the builder base must match the runtime
base image's OS; both are pinned in
[`../../orthanc-indexer-patched/Dockerfile`](../../orthanc-indexer-patched/Dockerfile)).

---

## Switch to `cold_path_cache` — full procedure

**Assumes you are starting from `legacy` mode with loose DICOMs in place and
Orthanc indexed.**

### 1. Archive everything

```bash
# from the stack root
conda activate ssc-pacs

# Preview first (dry-run is the default — no flag)
python scripts/cold_storage/archive_all_series.py

# Full run; workers=4 is a reasonable starting point
python scripts/cold_storage/archive_all_series.py --execute --workers 4

# Verify coverage (psql endpoint + credentials exported from .env as above)
psql -d stanford-stroke -c "
  SELECT COUNT(*) FILTER (WHERE dicom_archive_relpath IS NOT NULL) AS archived,
         COUNT(*) AS total FROM image_series;"
```

Both counts should match. Script is idempotent — rerun safely.

If a previous ingestion run reports "N/M series failed to compress", it
writes a JSON report to `image_ingestion_protocols/logs/compression_failures_*.json`
with per-series details. Those rows have `dicom_archive_relpath = NULL`. To
find and retry them:

```bash
python scripts/cold_storage/list_unarchived_series.py --count
python scripts/cold_storage/list_unarchived_series.py --patient <id>          # inspect
python scripts/cold_storage/archive_all_series.py --execute --patient <id>    # retry (idempotent)
```

`scripts/cold_storage/cleanup_loose_dicoms.py` already filters out NULL-archive rows, so
failed series are safe from accidental cleanup.

NIFTIs are **not** generated during ingestion in cold_path_cache mode.
See [`../recipes/dicom_processing.md`](../recipes/dicom_processing.md) for
the on-demand workflow via `scripts/dicom/dicom_to_nifti.py`.

### 2. Deploy the patched Orthanc image

```bash
# Build (once) — from the checkout root
cd orthanc-indexer-patched
docker build -t ssc-orthanc:patched-indexer .

# Edit docker-compose.yml
#   image: ssc-orthanc:patched-indexer

# Edit orthanc.json — add "RemoveMissingFiles": false to the Indexer block

# Swap (use the dc.sh wrapper — it resolves the DICOM mount from config.toml).
# From the stack root:
scripts/orthanc/dc.sh down
scripts/orthanc/dc.sh up -d

# Verify the patch banner at startup
docker logs ssc-orthanc | grep -i RemoveMissingFiles
```

Expected log line:
```
Indexer plugin: RemoveMissingFiles=false — files missing from disk
  will be KEPT in Orthanc's index (cold-storage mode)
```

### 3. Switch the web app to cold_path_cache

Edit `config.toml` (use your host's real paths):
```toml
[storage]
mode = "cold_path_cache"
dicom_data_root = "/path/to/imaging_data"      # warm cache (archives extract here)
default_archive_volume = "disk1"
eviction_ttl_hours = 24                         # TTL before warm files are evicted (code default 24h); tune to taste

[storage.archive_volumes.disk1]                 # canonical *.tar.zst store
root = "/path/to/compressed"
required = true
```

Initialise the volume's sentinel first (`python scripts/admin/manage_archive_volumes.py
init disk1 /path/to/compressed --execute`, or `adopt` for a non-empty tree) —
without it the volume reads as offline. More disks, per-dataset defaults and
offline behaviour: [archive volumes](archive_volumes.md).

Restart the web app — on a Linux/systemd host use `systemctl`; on macOS use a
launchd kickstart:
```bash
sudo systemctl restart ssc-web-app                    # Linux/systemd
# sudo launchctl kickstart -k system/com.ssc.webapp   # macOS
```

### 4. Validate warm/evict in the UI

Log in at `http://localhost:8043/app/` and click a few studies. You should
see a brief "Warming imaging cache…" spinner (seconds), then OHIF loads
normally.

Optional API-level test:
```bash
source .env
SUID="<some study>"
# Ensure cold first
curl -X POST -b cookies.txt http://localhost:8043/api/studies/$SUID/evict
curl      -b cookies.txt http://localhost:8043/api/studies/$SUID/cache-status
# Warm (returns 202 immediately; extraction runs in the background)
curl -X POST -b cookies.txt -w "%{http_code}\n" \
    http://localhost:8043/api/studies/$SUID/warm
# Wait for hot
curl      -b cookies.txt http://localhost:8043/api/studies/$SUID/cache-status
# Ready
curl      -b cookies.txt http://localhost:8043/api/ohif-link/$SUID
```

### 5. Remove loose files (the point of no return)

Once you're satisfied that warm/evict cycles work in the UI, run the
cleanup script. It only deletes a series' loose dir when all four of these
hold:

1. The archive exists at the study’s volume root joined to `dicom_archive_relpath` and is non-empty
2. The archive's file count matches the loose dir's file count
3. The series' `SeriesInstanceUID` is present in Orthanc's `dicomidentifiers`
   table (i.e. the patched Folder Indexer has indexed it)
4. Cached DICOMweb metadata contains distinct instances matching both Orthanc's
   indexed count and the loose-file count

With `--execute` it also deletes the cleaned series' `series_cache_state`
rows (absence reads as cold), so the UI immediately reflects the removal.

```bash
# from the stack root
conda activate ssc-pacs

# Dry-run by default — see exactly what would be deleted
python scripts/cold_storage/cleanup_loose_dicoms.py

# Limit to one patient for an initial test
python scripts/cold_storage/cleanup_loose_dicoms.py --patient <patient-id>

# Actually delete
python scripts/cold_storage/cleanup_loose_dicoms.py --execute

# After cleanup, verify Orthanc still has the full index
source .env
curl -s -u "${ORTHANC_ADMIN_USER}:${ORTHANC_ADMIN_PASSWORD}" \
  http://localhost:8042/statistics | python3 -c "
import sys,json; d=json.load(sys.stdin)
print(f'series={d[\"CountSeries\"]} instances={d[\"CountInstances\"]}')"

# Test warm in the UI again — should still work end-to-end.
```

For routine cleanup after each ingestion run, schedule the script via
cron with `--quiet --no-deep-verify` for fast incremental passes. Run a
deep-verify pass weekly to catch archive corruption.

The script aborts if `STORAGE_MODE != "cold_path_cache"` to prevent
accidental deletion in legacy mode.

---

## Watchdog and disk-space guard

The cache manager has three robustness invariants, all configured in
`[storage]` of `config.toml`:

```toml
warming_timeout_minutes      = 30      # stuck-warming watchdog
warming_disk_safety_factor   = 3.0     # required ≈ factor × compressed
warming_disk_min_free_bytes  = 104857600  # plus this much headroom
warm_workers                 = 2       # background extraction pool size
```

`warm_workers` bounds how many extractions run concurrently in
`app.state.warm_executor`. Extra `POST /warm` requests still get 202
immediately; their extractions queue until a worker is free. Sized to
match expected disk throughput — bump it if benchmarks show idle disk
during burst load.

### Stuck-warming watchdog

If a process crashes between archive extraction and the final
`status='hot'` mark, the series' row stays in `status='warming'`. Three layers
recover from this — no manual action is normally needed:

1. **On-demand (`warm_series()`, reached via `warm_study()`):** the next warm
   for that series acquires the per-series advisory lock (the dead warmer's
   lock was released when its connection died), sees `status='warming'` with
   `warming_started_at < now() - warming_timeout_minutes`, logs
   `warm_series: warming watchdog fired …`, and re-warms.
2. **Background reaper (`reap_stale_warming()`):** the eviction loop
   (every 15 min) resets any `warming` series row past `warming_timeout_minutes`
   back to `status='cold'` — but only if `pg_try_advisory_lock` succeeds,
   so a genuinely in-progress (slow) warm is never clobbered. This means a
   stuck row self-heals even if no one warms it again.
3. **UI / status reads:** `get_batch_cache_status` / the patient
   aggregates report a stale `warming` row as `cold`, so the Decompress
   button becomes clickable again immediately (it never gets wedged on a
   permanently disabled "Warming…").

If you want to clear a stuck row without waiting for the reaper, just
trigger a warm manually:

```bash
source .env
SUID="<study uid>"
curl -X POST -b cookies.txt http://localhost:8043/api/studies/$SUID/warm
```

To inspect the rows directly (cache state is now per-series):

```bash
# (psql endpoint + credentials exported from .env as above)
psql -d stanford-stroke -c "
  SELECT seriesinstanceuid, status, warming_started_at,
         now() - warming_started_at AS age, error_message
  FROM series_cache_state
  WHERE status = 'warming';"
```

To force-clear a row (rare; only if the watchdog is somehow not firing
and you cannot trigger a warm):

```bash
# (psql endpoint + credentials exported from .env as above)
psql -d stanford-stroke -c "
  UPDATE series_cache_state
  SET status = 'cold', warming_started_at = NULL, error_message = NULL
  WHERE seriesinstanceuid = '<series uid>';"
```

### Disk-space precheck

The estimate runs in two places:

1. **`POST /api/studies/{uid}/warm` route handler** — calls
   `cache_manager.estimate_warm_disk_space(uid)` *before* submitting the
   extraction to the background executor. If `required > available`, the
   route returns **507 Insufficient Storage** synchronously and no
   background work is queued. This is the path operators see in practice.
2. **Inside `warm_series()` (worker thread, reached via `warm_study()`)** —
   the same check runs again per series as a defensive second line in case
   disk fills between the route precheck and the worker starting. On failure
   the worker marks the series' row `status='cold'` and raises
   `InsufficientDiskSpaceError` to its own log line (no HTTP client is
   listening at this point).

Required free bytes are estimated as
`safety_factor × Σ(compressed archive sizes) + min_free_bytes`. The 507
response body is:

```json
{"detail": {
  "error": "insufficient_disk_space",
  "required_bytes": 12345678,
  "available_bytes":   234567,
  "target": "<dicom_data_root>/<slug>/<patient>/<study>/<series>"
}}
```

When you see this in the logs:
1. `df -h <dicom_data_root>` (the `[storage].dicom_data_root` path) to confirm.
2. Identify what's filling the disk — usually a runaway warm fan-out
   from the UI, or a cron job dumping into the same mount.
3. Once free space is restored, retrying the warm succeeds (idempotent;
   the row is at `cold`).

### Transactional eviction

`evict_study()` (a thin wrapper over `evict_series` for the study's series)
deletes a series' `series_cache_state` row **only after** its `rmtree`
succeeds. If `rmtree` fails (permissions, EBUSY, disk error), the row is
left intact, the failure is logged, and the API returns 500. The operator
must clear the underlying cause and retry.

### Health probe

`scripts/cold_storage/cold_storage_health.py` reports:
- count of stuck-warming rows;
- count of orphan `*.warming` directories on disk;
- free disk on `dicom_data_root`;
- distribution of `series_cache_state` rows by `last_accessed_at` bucket.

```bash
# Human output
conda activate ssc-pacs
python scripts/cold_storage/cold_storage_health.py

# JSON for monitoring tools
python scripts/cold_storage/cold_storage_health.py --json
```

Exit code is non-zero if any critical condition holds (stuck rows,
orphan dirs, or free disk below `--min-free-bytes`, default 5 GiB).

The scheduled probe is installed by the platform unit installer, not by hand —
there is no `deploy/systemd/cold-storage-health.*` to `sudo cp`. The installers render
it from templates (`deploy/systemd/*.in` for Linux, `deploy/launchd/*.plist.in` for macOS):

```bash
# Linux/systemd — installs the cold-storage-health.timer
sudo scripts/linux/install_systemd.sh

# macOS — installs com.ssc.cold-storage-health (StartInterval 900s)
sudo scripts/macos/install_launchd.sh
```

On Linux check it with `systemctl list-timers cold-storage-health.timer` and
`journalctl -u cold-storage-health.service -n 50`. On macOS the equivalents are:
```bash
sudo launchctl print system/com.ssc.cold-storage-health
tail -f ~/Library/Logs/com.ssc.cold-storage-health.log
```

The probe exits non-zero on any critical condition; the JSON report
(`--json`) can be wired into an alerting layer (see
[`../operations/observability.md`](../operations/observability.md)).

---

## API reference (cold storage)

| Endpoint | Auth | Purpose |
|----------|------|---------|
| `GET /api/storage-mode` | — | Returns `{"storage_mode": "cold_path_cache" \| "legacy"}` |
| `GET /api/studies/{uid}/cache-status` | — | Aggregate study status over its `series_cache_state` rows |
| `POST /api/studies/{uid}/warm` | yes | Queue extraction in `app.state.warm_executor`; returns **202** immediately. Returns **507** if a synchronous disk-space precheck fails. Watch `cache-status` for `hot`. |
| `POST /api/studies/{uid}/evict` | yes | Delete extracted files, clear the study's series_cache_state rows |
| `GET /api/series/{seriesinstanceuid}/cache-status` | — | `series_cache_state` row for the series |
| `POST /api/series/{seriesinstanceuid}/warm` | yes | Warm a single series (its own row); returns **202**. |
| `POST /api/series/{seriesinstanceuid}/evict` | yes | Evict a single series |
| `POST /api/cache-status/batch` | — | Accepts `uids`, `patient_keys`, `series_uids` (max 500 each, else **413**; the frontend's `getBatchCacheStatus` splits larger pages into several requests); returns `studies`, `patients`, `series` `{uid: status}` maps |
| `GET /api/ohif-link/{uid}` | — | Returns `{status: 'cold' \| 'warming' \| 'ready' \| 'error', url}`; with stale-state FS probe |

The frontend's `warmOhif.resolveOhifViewerUrl()` consumes these and handles
the full cold → warm → ready flow transparently. Users clicking a study in
the DataTable never see a raw cold error.

Expanding a previously unloaded study in the web-app-proxied OHIF sidebar
also queues decompression automatically, via its QIDO series-list request.
There is no added OHIF progress/completion UI. Failed submissions (offline
volume, insufficient space, etc.) are logged as `OHIF sidebar warm rejected`
or `OHIF sidebar warm submission failed`. If OHIF reuses metadata cached
before an eviction, use Decompress in the DataTable or reopen the viewer to
send a fresh request. Direct Orthanc OHIF on port 8042 bypasses this trigger.

---

## No images anywhere after a reboot (stale bind mount)

**Symptom:** every series fails to load, for every user, right after a host
reboot. Study/series lists, labels, and login all work — only pixel data is
missing. `GET /dicom-web/.../frames/1` returns **HTTP 500**, and the Orthanc
log repeats:

```
The specified path does not point to a regular file: The path does not point
to a regular file: /dicom-data/<slug>/<patient>/<study>/<series>/DICOM/IM-....dcm
```

**Cause:** not cold storage — the container lost sight of the DICOM tree. The
data filesystem mounts late (fstab `nofail`, LUKS unlocked from a keyfile), so
it can land *after* Docker has already started `ssc-orthanc`. Docker resolves a
bind mount exactly once, at container start, so the container captured the
empty stub directory underneath the mountpoint and keeps that view for its
whole lifetime. The files are fine on the host; the container simply cannot see
them.

Confirm in one command — the host and the container disagree:

```bash
ls "$(python3 -c "import tomllib;print(tomllib.load(open('config.toml','rb'))['storage']['dicom_data_root'])")" | wc -l
docker exec ssc-orthanc sh -c 'ls /dicom-data | wc -l'    # 0 == stale mount
```

**Fix:** re-resolve the bind mount.

```bash
docker restart ssc-orthanc
```

**Prevention** (already installed): `scripts/linux/install_systemd.sh` writes a
`docker.service` drop-in — `/etc/systemd/system/docker.service.d/10-ssc-data-mounts.conf`
— with `RequiresMountsFor=` pointing at the mountpoint of the `[storage]` roots,
plus the same directive on `ssc-web-app` and the cold-storage units. Re-run the
installer after moving the data to a different filesystem:

```bash
sudo scripts/linux/install_systemd.sh
systemctl show docker -p RequiresMountsFor      # verify
```

If the disks are not mounted when you run the installer, the mountpoints cannot
be derived — set `DATA_MOUNTS` / `BACKUP_MOUNTS` in `deploy.env` instead.

---

## Repairing a poisoned DICOMweb metadata cache (OHIF spins forever)

**Symptom:** OHIF hangs on the loading logo for a series, and
`GET /dicom-web/studies/{s}/series/{s}/metadata` returns **HTTP 400**
(`The series metadata json does not contain an array`). The series is fine on
disk and warms normally — only the metadata is broken.

**Cause:** Orthanc cached that series' metadata while its files were evicted, so
it cached an empty array, permanently. See the metadata-cache invariant in
`design.md`. Prevention is in place (cleanup won't delete loose files before the
cache exists), but pre-existing damage needs repairing.

Find and repair it:

```bash
# How many series are affected? (report only — no warming, no writes)
python scripts/data_integrity/repair_dicomweb_metadata_cache.py

# Repair series that are already warm — no extraction, effectively free
python scripts/data_integrity/repair_dicomweb_metadata_cache.py --execute --hot-only

# Repair everything (warm -> rebuild -> evict, batched; slow, do it when idle)
python scripts/data_integrity/repair_dicomweb_metadata_cache.py --execute

# Scope it
python scripts/data_integrity/repair_dicomweb_metadata_cache.py --execute --patient <patient-id>
```

Safe to interrupt and re-run — it re-discovers what is still broken each time.
Series that were already warm are left warm; only ones the script warmed itself
are evicted again. A single affected series also self-heals the next time a user
warms it (`cache_manager` rebuilds the cache on warm).

A nonempty cache can also be incomplete: OHIF then shows only a subset of the
slices. Size alone does not establish health. The warm and cleanup checks now
compare distinct cached instance counts with the Orthanc index, without reading
DICOM files. The repair script above discovers missing/empty caches by size;
it does not discover partial caches. Stale filenames may require targeted
re-registration even after warming and rebuilding metadata. See
[partial metadata diagnosis and the efficient fleet audit plan](../operations/reconciliation.md#partial-dicomweb-metadata-and-stale-filenames).

Spot-check one series without creating a cache while cold (from the stack root):

```bash
python - <<'PYTHON'
import sys
sys.path.insert(0, "web-app")
from orthanc_client import orthanc_series_id, series_metadata_cache_is_healthy

oid = orthanc_series_id("<SeriesInstanceUID>")
print("complete cached instance count:", bool(oid) and series_metadata_cache_is_healthy(oid))
PYTHON
```

---

## Repairing stale index entries (duplicate-path rot)

Because the patched indexer runs with `"RemoveMissingFiles": false`, it never
prunes `Files` rows whose underlying file disappears. That is **correct** for
cold studies (their files legitimately come and go). But if a series' DICOMs ever
lived under the *wrong* directory before being reorganized — e.g. an earlier
migration/re-ingest placed files under a different study dir, which the indexer
recorded, then the data moved to its canonical `image_series.dicom_dir_path` — an
Orthanc instance can end up with **two `Files` rows**: one valid (correct dir) and
one stale (wrong dir, file gone). The plugin resolves an instance with
`SELECT path FROM Files WHERE instanceId=?` and takes the *first* row, so it
intermittently returns the dead path → Orthanc 500 → **OHIF shows a blank pane**.

`scripts/cold_storage/prune_stale_index_paths.py` detects and removes only those
stale rows. Detection is **structural and warm-state independent**: a row is stale
iff its directory ≠ the DB-canonical dir for the instance's *true*
SeriesInstanceUID (instance→series from Orthanc `/tools/find`; series→dir from
`image_series.dicom_dir_path`). It never consults the filesystem, so it also cleans
stale rows for studies that are currently cold, while leaving their *valid*
(currently-missing) rows intact.

```bash
conda activate ssc-pacs

# Report only (default). One patient, or all.
python scripts/cold_storage/prune_stale_index_paths.py --patient <patient-id>
python scripts/cold_storage/prune_stale_index_paths.py --json   # all patients + JSON report

# Apply. Briefly STOPS Orthanc, backs up the index DB, deletes stale rows, restarts.
python scripts/cold_storage/prune_stale_index_paths.py --patient <patient-id> --execute --yes
python scripts/cold_storage/prune_stale_index_paths.py --execute            # global
```

Safety: dry-run by default; never deletes an instance's last `Files` row (the
`Attachments` table does not cascade); pre-edit DB is backed up to
`maintenance/index-prune-reports/backups/`; an attachment-orphan invariant is
asserted before the edited DB is restored; idempotent (a second run finds 0).
Instances whose *every* row is stale are reported and only removed with
`--delete-orphans` (via Orthanc REST, which cleans both tables). The brief Orthanc
stop is an OHIF/Explorer outage (~1–3 min); a single global `--execute` covers all
patients in one stop/start. JSON reports land in `maintenance/index-prune-reports/`.

---

## Mode comparison

| | `legacy` | `cold_path_cache` |
|---|---|---|
| Canonical store | Loose DICOMs in legacy tree | `*.tar.zst` in archive tree |
| Docker mount | Legacy tree (r/o) | Legacy tree (r/o, mostly empty) |
| Custom Orthanc image | Not required | **Required** (`ssc-orthanc:patched-indexer`) |
| `RemoveMissingFiles` | N/A | Must be `false` in `orthanc.json` |
| Warm API calls | N/A | None to Orthanc; just filesystem extract |
| Evict API calls | N/A | None to Orthanc; just filesystem delete |
| Ingestion workflow | Copy loose files; Orthanc picks up | Copy loose files; compress; Orthanc picks up; optional cleanup |

---

## Switching back to `legacy`

If you need to roll back:

1. Restore all loose files to `dicom_data_root` (from backup or by
   batch-extracting archives).
2. Edit `config.toml` → `mode = "legacy"`
3. Restart the web app.
4. You can keep the patched Orthanc image — it's a strict superset of the
   stock one, behaving identically when `RemoveMissingFiles` is unset (the
   flag defaults to `true`).

---

## Key files

| File | Purpose |
|------|---------|
| `web-app/cache_manager.py` | `warm_series`/`evict_series` (per-series primitives), `warm_study`/`warm_patient`/`evict_study` (thin wrappers), `get_cache_status`, `get_series_cache_status`, `run_eviction`, `estimate_warm_disk_space` (route precheck) |
| `web-app/routes/cold_storage.py` | study `POST /warm`/`/evict`/`/cache-status`, series `POST /series/{uid}/warm`/`/evict`/`/cache-status`, `POST /cache-status/batch`, `/storage-mode` |
| `web-app/routes/proxy.py` | Queue study decompression on authorized QIDO series listings; hold queued/warming series metadata requests until extraction completes (bounded) |
| `web-app/app.py` | Lifespan owns `app.state.warm_executor` (`ThreadPoolExecutor(max_workers=WARM_WORKERS)`); defensive ohif-link FS probe |
| `web-app/src/api/warmOhif.js` | Frontend warm flow (mode-agnostic cold/warming handling) |
| `scripts/cold_storage/archive_all_series.py` | Offline archiver — populates `dicom_archive_relpath` for the existing tree |
| `scripts/cold_storage/cleanup_loose_dicoms.py` | Safely delete loose DICOMs whose archive exists and Orthanc has indexed (dry-run by default; cron-friendly) |
| `scripts/cold_storage/list_unarchived_series.py` | List series with loose files but no archive — triage compression failures |
| `scripts/dicom/dicom_to_nifti.py` | On-demand DICOM → NIFTI from a loose dir, a cold archive, or by series UID (optionally warming) |
| `maintenance/scripts/orthanc_path_availability_test.py` (site-local, gitignored) | Automated DICOMweb path-availability probe |
| `maintenance/scripts/orthanc_holdout_case.py` (site-local, gitignored) | Manual OHIF holdout test (hide/restore a patient) |
| `orthanc.json` | `Indexer.RemoveMissingFiles` must be `false` for `cold_path_cache` |
| `docker-compose.yml` | `image: ssc-orthanc:patched-indexer` |
| `config.toml` | `[storage].mode` and paths |
| `orthanc-indexer-patched/` | Source for the custom Folder Indexer plugin |

### Database changes (auto-applied on Web App restart)

- `image_series.dicom_archive_relpath TEXT` — populated by archiver / ingestion protocol
- `series_cache_state` table (PK `seriesinstanceuid`) — per-series cold/warming/hot/error/queued status; powers warm/evict, the stuck-warming watchdog, and the derived study/patient aggregates. Created by Alembic revision `0010_series_cache_state`, which dropped the former per-study `cache_state` table (backfilling it by fanning each study row to its series) and the dead `orthanc_resource_map` table.

See [`../reference/data_stores.md`](../reference/data_stores.md) for column details.
