# Restore runbook

Use this when a database is lost, corrupted, or accidentally truncated.
Backup strategy and RTO/RPO targets live in
[`backup_strategy.md`](backup_strategy.md).

For encrypted remote copies, first retrieve artifacts into a new staging
directory using [`remote_backups.md`](remote_backups.md), then follow the
database/Orthanc restore procedures below. Restored SHA-256 sidecars may name
the original source paths: verify the restored files explicitly, not the
still-live originals.

**Audience:** any maintainer with `sudo` and `psql` access. The procedure
should be doable cold (no prior rehearsal in the same session) — if any
step is unclear, fix the doc, not your memory.

---

## What a complete recovery restores

Throughout this runbook, **`$BR`** is the backup root — `config.toml`
`[backup].backup_root`. Set it once per session:

```bash
cd /opt/ssc-pacs/ssc-pacs/stanford-stroke-pacs
BR=$(python3 -c "import tomllib;print(tomllib.load(open('config.toml','rb'))['backup']['backup_root'])")
```

A full recovery touches four independent backup artifacts (all under `$BR`,
except the cold mirror). Restore whichever you lost, in this order:

1. **`stanford-stroke`** — Web App data: annotations, users, labels, prefs — §1.
   *Fatal loss; no other copy.*
2. **`orthanc_db`** — Orthanc's index — §2.
3. **Orthanc storage volume** (`<project>_ssc-orthanc-storage`) — the **only
   copy** of OHIF-authored SR annotations + the Folder Indexer `indexer-plugin.db`
   — §2d. Restore it **together with `orthanc_db`**: they reference each other by
   attachment UUID, and the indexer DB's container-relative paths
   (`/dicom-data/...`) make the volume portable as long as the mount point stays
   `/dicom-data`.
4. **Cold DICOM archives** — §3 (dev: re-ingest from source instead; prod: from
   the Tier 2 mirror).

Pre-flight (§0) and the acceptance drill (§5) apply to all of them. For moving
everything to a **new host**, see [`cluster_migration.md`](cluster_migration.md).

---

## 0. Pre-flight (every restore)

```bash
# 1. Confirm latest backups exist and are recent
ls -lh "$BR/stanford-stroke/" "$BR/orthanc_db/" "$BR/orthanc_storage/"

# 2. Verify checksums (catches silent disk corruption)
( cd "$BR/stanford-stroke"  && sha256sum -c latest.dump.sha256 )
( cd "$BR/orthanc_db"       && sha256sum -c latest.dump.sha256 )
( cd "$BR/orthanc_storage"  && sha256sum -c latest.tar.gz.sha256 )   # if restoring the volume

# 3. Confirm the PG client major matches the server major
#    ("$DB_USER" comes from .env, sourced below)
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -c 'SHOW server_version;'
pg_dump --version    # must be >= server_version
```

If checksums fail or the client is older than the server, **stop** and
fix that first. A failed checksum means the dump is unusable — try the
previous timestamped dump in the same directory.

Always source `.env` for credentials rather than typing the password:

```bash
set -a; . /opt/ssc-pacs/ssc-pacs/stanford-stroke-pacs/.env; set +a
export PGHOST="$DB_HOST" PGPORT="$DB_PORT" PGPASSWORD="$DB_PASSWORD"   # endpoint from .env, never libpq's 5432 default
```

---

## 1. Restore `stanford-stroke` (Web App data)

This is the **fatal-loss** DB — annotations, users, label defs, preferences.

### 1a. Restore into a scratch DB first (always do this)

```bash
DEST=stanford_stroke_restore_test_$(date -u +%Y%m%d_%H%M)
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DEST"

pg_restore \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
    -d "$DEST" \
    --no-owner --no-privileges \
    --jobs=4 \
    "$BR/stanford-stroke/latest.dump"

# Spot-check
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DEST" -c "
  SELECT 'image_series'  AS t, count(*) FROM image_series
  UNION ALL SELECT 'annotations',     count(*) FROM annotations
  UNION ALL SELECT 'users',           count(*) FROM users
  UNION ALL SELECT 'label_definitions', count(*) FROM label_definitions;"
```

If counts look right, go to 1b. Otherwise try an older dump.

### 1b. Cut over to production

**Pause writers first** so you don't lose new annotations made between
"backup taken" and "restore performed":

```bash
sudo systemctl stop ssc-web-app   # macOS: sudo launchctl bootout system/com.ssc.webapp
```

Then promote the scratch DB. Two options:

**Option A — rename swap (fast, atomic, no superuser DDL replay):**

```bash
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -c "
  ALTER DATABASE \"stanford-stroke\" RENAME TO \"stanford-stroke-broken-$(date -u +%Y%m%dT%H%M)\";
  ALTER DATABASE \"$DEST\" RENAME TO \"stanford-stroke\";
"
```

**Option B — drop + restore in place:**

```bash
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -c \
    'ALTER DATABASE "stanford-stroke" RENAME TO "stanford-stroke-broken-tmp";'
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" stanford-stroke
pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d stanford-stroke \
    --no-owner --no-privileges --jobs=4 \
    "$BR/stanford-stroke/latest.dump"
```

Option A is preferred — the broken DB stays around (renamed) for forensic
analysis and you get a sub-second cutover.

Restart Web App and validate:

```bash
# macOS: sudo launchctl bootstrap system /Library/LaunchDaemons/com.ssc.webapp.plist
sudo systemctl start ssc-web-app
curl -sf http://localhost:8043/api/labels/summary | python3 -m json.tool | head
```

> **Alembic note:** the dump preserves the `alembic_version` table, so a
> restored DB is already at the same schema revision as the source. **Do
> not** run `alembic stamp` after a restore — Web App's `init_db()` will
> see head and emit no DDL. If you restored from a dump older than the
> current code's head revision, `init_db()` will roll the schema forward
> automatically. See [`schema_migrations.md`](schema_migrations.md).

Once you've confirmed the app is healthy for at least 24 h, drop the
broken DB:

```bash
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres \
    -c 'DROP DATABASE "stanford-stroke-broken-...";'
```

---

## 2. Restore `orthanc_db` (Orthanc index)

Orthanc's index is **rebuildable** from the DICOMs, but a restore from the
dump is far faster than re-registering the whole corpus (check the current
scale with `GET /statistics` — it reports the live study/series/instance
counts). Prefer the dump. Note there is **no continuous re-scan** on startup
(`Folders: []`), so a from-scratch rebuild is not automatic — see §2c.

### 2a. Restore into a scratch DB

```bash
DEST=orthanc_db_restore_test_$(date -u +%Y%m%d_%H%M)
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DEST"

pg_restore \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
    -d "$DEST" \
    --no-owner --no-privileges \
    --jobs=4 \
    "$BR/orthanc_db/latest.dump"

# Spot-check (Orthanc tables: resources, attachedfiles, metadata, etc.)
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DEST" -c "
  SELECT relname, n_live_tup
  FROM pg_stat_user_tables
  ORDER BY n_live_tup DESC LIMIT 10;"
```

### 2b. Cut over

```bash
cd /opt/ssc-pacs/ssc-pacs/stanford-stroke-pacs

# Stop Orthanc so it lets go of orthanc_db. Use dc.sh — a bare `docker compose`
# fails the ${DICOM_MOUNT_SOURCE:?} guard.
scripts/orthanc/dc.sh down

psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -c "
  ALTER DATABASE orthanc_db RENAME TO orthanc_db_broken_$(date -u +%Y%m%dT%H%M);
  ALTER DATABASE \"$DEST\" RENAME TO orthanc_db;
"

scripts/orthanc/dc.sh up -d
docker logs -f ssc-orthanc | grep -i 'index\|ready\|http'
```

### 2c. (Last resort) rebuild the index

If both `orthanc_db` and its most recent dump are unusable, the index must be
rebuilt — but note this is **not** an automatic on-boot re-scan. In
`cold_path_cache` mode the DICOM tree is **empty at rest** (files live in
`*.tar.zst` archives), and `orthanc.json` runs no continuous scan
(`Folders: []`), so a fresh Orthanc boots with an empty index.

Rebuilding means, per study: **warm** the series (extract archives back to
`dicom_data_root`) and then **register** the materialized folders via bounded
scoped passes (`scripts/cold_storage/reindex_missing_series.py`, which drives
the patched indexer's `POST /indexer/scan`). Across the whole corpus this is a
multi-day operation and re-creates OE2 labels — read
`docs/cold_storage/` for the full procedure. Restoring the dump (§2a/§2b)
plus the storage volume (§2d) is dramatically preferable.

### 2d. Restore the Orthanc storage volume (OHIF SR annotations + indexer DB)

The `ssc-orthanc-storage` volume holds the **only copy** of OHIF-authored SR
annotations plus the Folder Indexer's `indexer-plugin.db`. Restore it **together
with `orthanc_db` (§2)** — they reference each other by attachment UUID. The
indexer DB's stored paths are container-relative (`/dicom-data/...`), so the
restored volume is portable across hosts as long as the new container keeps the
DICOM bind-mount at `/dicom-data` (no reindex needed).

```bash
cd /opt/ssc-pacs/ssc-pacs/stanford-stroke-pacs
ARCHIVE="$BR/orthanc_storage/latest.tar.gz"
sha256sum -c "${ARCHIVE}.sha256"          # pre-flight integrity

VOL=stanford-stroke-pacs_ssc-orthanc-storage

# Stop Orthanc so nothing is using the volume (dc.sh — bare compose fails the
# DICOM_MOUNT_SOURCE guard).
scripts/orthanc/dc.sh down

# Wipe + reload the named volume. busybox tar reads the gzip stream; running as
# root in-container avoids host permission issues with the volume's files.
docker run --rm -i -v "$VOL:/vol" alpine sh -c 'rm -rf /vol/* && tar -xzf - -C /vol' < "$ARCHIVE"

scripts/orthanc/dc.sh up -d
docker logs -f ssc-orthanc | grep -i 'index\|ready\|http'
```

Verify the SR annotations are back — compare against the pre-incident SR count
(record it before any destructive step; `GET /statistics` / the query below):

```bash
set -a; . /opt/ssc-pacs/ssc-pacs/stanford-stroke-pacs/.env; set +a
curl -s -u "$ORTHANC_ADMIN_USER:$ORTHANC_ADMIN_PASSWORD" \
     -X POST http://localhost:8042/tools/find \
     -d '{"Level":"Series","Query":{"Modality":"SR"},"Expand":false}' \
  | python3 -c 'import sys,json; print("SR series:", len(json.load(sys.stdin)))'
```

To restore into a **scratch** volume instead (drill, no prod impact), swap `VOL`
for a throwaway name and skip the compose down/up.

---

## 3. Restore cold archives (DORMANT — production-only)

**Not applicable on dev** (no mirror is being maintained — DICOMs are
recoverable by re-running the image ingestion protocol against the
source data).

In production, once the cold mirror is enabled (see
`backup_strategy.md` §4):

```bash
# Stop hot warming first to avoid races
# (warming reads from the archive volumes; if you're restoring INTO
# one from the mirror, no warm should be in flight)

# The mirror holds one tree per archive volume: $COLD_MIRROR_DEST/<volume>/.
# ROOT = config.toml [storage.archive_volumes.<VOL>].root
VOL=disk1
ROOT=$(python3 -c "import sys,tomllib;print(tomllib.load(open('config.toml','rb'))['storage']['archive_volumes'][sys.argv[1]]['root'])" "$VOL")

# Restore the whole volume (repeat per volume)
rsync -a --info=stats2 "$COLD_MIRROR_DEST/$VOL"/ "$ROOT"/

# Or restore a single series
rsync -a "$COLD_MIRROR_DEST/$VOL/<series-relative-path>/" "$ROOT/<series-relative-path>/"

# The volume must read as online again (its .ssc-volume sentinel restored)
python scripts/admin/manage_archive_volumes.py status
```

From the restic imaging tier instead, restore per volume with
`remote_backup.py restore imaging --volume <VOL> …` ([remote backups](remote_backups.md),
[archive volumes](../cold_storage/archive_volumes.md)).

Then verify by warming a recently-restored series:

```bash
curl -X POST -b cookies.txt http://localhost:8043/api/studies/<uid>/warm
```

---

## 4. Validate without touching production

For drills (or to vet a backup without disrupting users), restore into a
scratch DB and run read-only queries against it. Never alter the
production DB during a drill.

```bash
DEST=ws01_drill_$(date +%s)
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DEST"
pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DEST" \
    --no-owner --no-privileges --jobs=4 \
    "$BR/stanford-stroke/latest.dump"

# Compare against production
for tbl in image_series annotations users label_definitions; do
    prod=$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d stanford-stroke -tAc "SELECT count(*) FROM $tbl")
    drill=$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DEST"          -tAc "SELECT count(*) FROM $tbl")
    printf "%-20s prod=%s drill=%s\n" "$tbl" "$prod" "$drill"
done

# Tear down the drill DB
dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DEST"
```

---

## 5. Acceptance gate — last successful drill

| Date | DB(s) | Result | Run by |
|---|---|---|---|
| 2026-04-15 | `stanford-stroke`, `orthanc_db` | PASS — row counts match production for `image_series`, `annotations`, `users`, `label_definitions`, plus top-10 Orthanc tables by row count | claude (acceptance drill) |

Run this drill quarterly. **A re-drill is due** — the last recorded run
predates the current platform migration (different service manager, backup
root, and PostgreSQL install). Update the table after each run.

After restoring the research database on a different host, map its volume names and loose root in the target configuration. See the [host migration procedure](cluster_migration.md#3-configure-the-target-roots).
