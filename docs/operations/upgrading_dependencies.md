# Upgrading dependencies

The PACS stack pins every layer — Python packages, the upstream Orthanc
image, and the web app frontend's npm deps — so that a rebuild months from
now produces the same bytes. This doc covers how to bump a pin on purpose.

---

## What is pinned, and where

Python deps are split across **two** pinned requirement sets, each scoped
to a distinct surface (there is no conda `environment.yml` — the env is
provisioned straight from these files):

| Layer | File | Form |
|---|---|---|
| Stack scripts + ingestion pipeline | `stanford-stroke-pacs/requirements.txt` | `pkg==X.Y.Z` |
| Web App runtime | `stanford-stroke-pacs/web-app/requirements.txt` | `pkg==X.Y.Z` |
| Web App dev/test | `stanford-stroke-pacs/web-app/requirements-dev.txt` | `pkg==X.Y.Z` (pytest, ruff, mypy, …) |
| Web App Node deps | `stanford-stroke-pacs/web-app/package-lock.json` | npm lockfile |
| Upstream Orthanc image | `orthanc-indexer-patched/Dockerfile` | `FROM orthancteam/orthanc@sha256:...` |
| Patched Orthanc image | `stanford-stroke-pacs/docker-compose.yml` | local tag `ssc-orthanc:patched-indexer` (rebuild-driven) |

---

## Bump a Python package

1. Activate the env:
   ```bash
   conda activate ssc-pacs
   ```
2. Edit the pin in **every** requirement set where the package appears —
   a shared dep like `psycopg2-binary` or `python-dotenv` is listed in both
   files. Keep versions in sync across them.
3. Apply the change (install whichever sets you touched):
   ```bash
   pip install -r stanford-stroke-pacs/requirements.txt              # stack scripts + ingestion
   pip install -r stanford-stroke-pacs/web-app/requirements.txt      # web app runtime
   ```
4. Re-run the test suite (`make test` from the checkout root), then smoke-test:
   ```bash
   # Linux (systemd):  sudo systemctl restart ssc-web-app
   # macOS (launchd):  sudo launchctl kickstart -k system/com.ssc.webapp
   sudo systemctl restart ssc-web-app
   sudo journalctl -u ssc-web-app -n 50   # macOS: tail -n 50 ~/Library/Logs/ssc-web-app.err
   curl -sf http://localhost:8043/healthz
   ```
5. Commit the pin change.

## Bump a Node package

1. In `stanford-stroke-pacs/web-app/`, edit `package.json` for the desired
   version range, then:
   ```bash
   npm install   # updates package-lock.json
   ```
2. Commit both `package.json` and `package-lock.json`.
3. Rebuild and roll out:
   ```bash
   npm ci && npm run build
   sudo systemctl restart ssc-web-app   # macOS: sudo launchctl kickstart -k system/com.ssc.webapp
   ```

Note: production builds use `npm ci` (not `npm install`) so that a
lockfile drift fails the build instead of silently resolving.

Adding a new Python dependency: pin it in whichever of the two requirement
sets owns that surface (there is no conda `environment.yml`), then `pip
install -r` that file.

## Qualify OHIF and Orthanc independently

Follow stable **Orthanc OHIF plugin** releases for the viewer. Review quarterly and on relevant advisories. Read the [official image release notes](https://github.com/orthanc-server/orthanc-builder/blob/master/release-notes-docker-images.md) for the embedded viewer, core, OS and database plugin versions. The app's npm lockfile governs the research frontend. Orthanc packages OHIF inside a native plugin.

### Retain the running artifact and build a candidate

From the checkout root, capture the running image ID, give it a unique retained tag, and save that image to protected backup storage before changing the production tag. Verify that the retained tag resolves to the recorded ID. Keep rollback artifacts outside Docker's prune lifecycle. Record checkout revision and dirty files, host architecture, builder and donor digests, versions returned by Orthanc's authenticated `/system` and `/plugins/{id}`, and the enabled plugin list. Log versions only.

```bash
image_id=$(docker inspect --format '{{.Image}}' ssc-orthanc)
suffix=${image_id#sha256:}
retained=ssc-orthanc:retained-${suffix:0:12}
viewer=ssc-orthanc:ohif-1.8-${suffix:0:12}
docker tag "$image_id" "$retained"
docker build --build-arg PATCHED_BASE="$retained" -t "$viewer" - < orthanc-indexer-patched/Dockerfile.ohif
```

The viewer recipe copies the official 1.8 plugin (OHIF 3.12.0) from the pinned 26.4.0 image onto the retained base. Use a new candidate tag for each new donor. When promoting a viewer, pin the same tested donor in the default fresh-install Dockerfile and run the synthetic image check with `--expect-ohif-plugin` and the released plugin version. Keep production Compose on its existing image during qualification. For the separate 1.13.1 server qualification, run `orthanc-indexer-patched/build-server-candidate.sh`. It builds the vendored indexer and checksum-verified DICOMweb 1.24 with the long-text patch. Verify the loaded indexer version and exercise its behavior. A successful build alone cannot establish compatibility.

### Start the isolated rehearsal

Use the ssc-pacs Python environment. The preparer exports committed stack sources and copies the current frontend build into a fresh private directory. Build the frontend from that revision first when frontend changes are involved. The rehearsal has its own database credentials, project-prefixed Docker volumes, archive, loose files, and volume sentinel. Reserve loopback ports 15432, 18042 and 18043. Use a clean shell environment for every staging process so exported production settings cannot override the rehearsal files.

```bash
repo=$PWD
stage=$(python orthanc-indexer-patched/staging/prepare.py)
python orthanc-indexer-patched/staging/synthetic.py "$stage"
cd "$stage"
rehearse() {
  env -i PATH="$PATH" HOME="$HOME" STAGE_IMAGE="$1" docker compose --project-directory "$stage" -f "$stage/compose.yaml" \
    --env-file "$stage/stanford-stroke-pacs/.env" "${@:2}"
}
rehearse "$retained" config --images
rehearse "$retained" up -d
(cd stanford-stroke-pacs/web-app && env -i PATH="$PATH" HOME="$HOME" uvicorn app:app --host 127.0.0.1 --port 18043) &
```

In another clean shell under the rehearsal stack root, register the generated dataset with `python scripts/admin/manage_datasets.py add --slug rehearsal --name Rehearsal`, then run `python image_ingestion_protocols/execute_image_ingestion_protocol.py --config ../ingest.yaml`. Use the staging user administration command to create a reviewer with the Rehearsal grant and a user with empty grants. Log into the staging web app. Run the checks below on the baseline, then switch only the staging Orthanc service with `rehearse "$viewer" up -d orthanc`. Preserve the same staging database, volume and browser profile through the viewer rollback. Stop staging afterward with `rehearse "$retained" stop` and stop its uvicorn process.

With Chrome and Playwright installed in the rehearsal environment, run `python "$repo/orthanc-indexer-patched/staging/browser_smoke.py" "$stage"`. This creates two synthetic smoke-test users, checks dataset access, opens a CT, advances a slice, and exercises MPR and MIP. Use the same private workspace for each image.

### Acceptance record for each release

Record actual artifact ID, date, operator, versions, baseline result, candidate result, rollback result, and open failures. Record aggregate counts and sanitized diagnostics. Run `make test` and `make lint` for the revision being qualified.

| Check | Required observation |
|---|---|
| Actual browser through the authenticated app | Pixels render in preview and second screen. Trackpad and arrow advance slices. MIP slab and MPR work. A small dialog opens and closes. Repeat with a previously used browser profile. |
| Dataset grants and cold storage | Restricted user cannot read an ungranted study. Expand a cold prior and verify it warms and renders. After evict and warm, counts and decoded frames match. |
| Viewer writes and rollback | Save both SR and SEG. Reopen geometry on the referenced image. Revert staging to the retained image and reopen both objects there too. |
| Server plugins | Scoped ingestion and force scan register only expected files. A scan overlapping a `.warming` directory skips it. Restart preserves counts and stored reports. |
| DICOMweb | Run `python orthanc-indexer-patched/tests/check_dicomweb_sequences.py --image IMAGE` on baseline and candidate. All three comment lengths must pass QIDO, full metadata, original file and pixel-frame checks. |
| PostgreSQL migration | From a matched backup pair, restore into a separate restricted DB and volume. Record resource counts, migrate the clone from PostgreSQL plugin revision 10 to 11, time startup, compare counts, open archived imaging and saved reports. Restore the original pair to scratch and demonstrate the retained image reads it. |

### Production change and recovery

Promote viewer and server in separate windows. Resolve the actual mount names and source paths with filtered Docker inspection and verify archive volume sentinels. Capture the installed configuration in restricted backup storage, including the stack .env, config.toml, Orthanc JSON and user file, host rules, Compose overrides and installed service overrides. Preserve ownership and mode. Verify file digests privately against independently restored copies. Never attach the secrets, rendered Compose configuration, or database credentials to release evidence.

Before a server change, quiesce all writers, including ingestion, DICOM sends, web uploads and maintenance jobs. Drain active operations. Take a coordinated **orthanc_db dump and Orthanc storage volume snapshot** during that write freeze. Also verify recovery of the research DB and cold archive volumes. The volume contains the indexer SQLite DB and Orthanc-owned SR/SEG objects. Follow the [restore runbook](restore_runbook.md) to validate the pair on isolated storage. Separate nightly backup timestamps alone do not establish a coordinated checkpoint. Retain writes on hold until checks finish.

Once all checks pass, tag the **tested image ID** as `ssc-orthanc:patched-indexer` and recreate only Orthanc with `scripts/orthanc/dc.sh up -d --no-deps --force-recreate orthanc` from the stack root. Verify versions, dataset-scoped access, image frames, prior reports, counts and logs before reopening writes. For a viewer rollback, retag the retained ID and recreate the service. After a server schema migration, restore the pre-upgrade matched pair before starting the retained image. If writes have resumed, quiesce again and preserve and reconcile new studies and reports before any restore.
## Security / CVE-driven upgrades

Review pinned versions quarterly (or whenever a CVE advisory lands for a
pinned package). For anything load-bearing (psycopg2, fastapi, PyJWT,
bcrypt, requests, Orthanc), treat an upgrade like any other change:
smoke-test, watch for regressions, commit with a note explaining the
advisory.

For application packages, revert the pin and lockfile together, rebuild the previous artifact and follow its service-specific rollout procedure.

## Qualification record · 2026-12-11

The rehearsal used generated CT studies, new PostgreSQL data and Docker volumes, and local Chrome. The viewer-only candidate subsequently entered production as v3.1.

| Local artifact | Image ID (prefix) | Observations |
|---|---|---|
| Retained production image | `fdb1b06b61db` | Orthanc 1.12.10, OHIF plugin 1.7, DICOMweb 1.22, indexer reporting mainline, PostgreSQL index plugin 10.0 |
| Viewer-only candidate | `fb5bb4df8440` | Official OHIF plugin 1.8 on the retained base. Chrome rendered CT, enforced dataset grants, stepped a slice, entered MPR and applied a MIP slab. Browser saves produced one SR and one painted SEG. |
| Server candidate | `8c7a28aad333` | Orthanc 1.13.1 loaded DICOMweb 1.24 with the long-comment patch, indexer 1.1.0, OHIF plugin 1.8 and PostgreSQL index plugin 11.0. Scoped force scan skipped a synthetic .warming folder. Eviction retained the index. A sidebar series-list request restored the files. Embedded and detached browser views rendered CT. |

Both candidate images passed the QIDO, metadata, original-file and frame checks for short, empty and long nested text. The candidate DICOMweb upstream unit test passed. The synthetic index dump and stopped storage volume snapshot passed their checksum checks. Restoring the pair into two separate destinations let us run the server migration on one and boot the retained image on the other. All 48 CT instances, the SR and the SEG matched their original byte digests after migration, after rollback and after the candidate cold-cache exercise. The retained viewer displayed the saved SR measurement on its referenced slice.

For future drills, after saving SR and SEG run `python "$repo/orthanc-indexer-patched/staging/verify_objects.py" "$stage" --record` before backup. Omit `--record` after restore or a cache cycle to compare every instance against that inventory.

On December 11, the workstation reviewer confirmed that trackpad scrolling, second-screen placement, dialogs in the preview pane and the restored SEG overlay worked. The viewer-only candidate passed workstation acceptance. During the December 11 maintenance window the operator verified the protected configuration archives, reloaded the saved baseline image, and promoted viewer image `fb5bb4df8440` to `ssc-orthanc:patched-indexer`. Production checks confirmed the mounted volumes, configuration, index counts, sampled CT frame and SR bytes, viewer assets, web app health and authentication requirement. The rollback tag is `ssc-orthanc:retained-fdb1b06b61db`. Host-local recovery files are under `~/.local/state/ssc-pacs/viewer-rollbacks/20261212T004943Z/` for the deployment account.

On current main, the standard fresh-install Docker build includes OHIF 3.12.0. At the original v3.1 tag, build the patched core first and then apply `Dockerfile.ohif` to that base. Qualify the rebuilt image before deploying it. For exact baseline recovery, use the saved rollback image.

The separate Orthanc server upgrade awaits a timed full-size migration and restore rehearsal using a coordinated index and storage backup pair.
