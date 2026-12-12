# orthanc-indexer-patched

A small fork of the [Orthanc Folder Indexer plugin](https://orthanc.uclouvain.be/book/plugins/indexer.html)
with two SSC changes: the **`RemoveMissingFiles`** flag and an **on-demand scoped scan
endpoint** (`POST/GET /indexer/scan`). See **[PATCHES.md](PATCHES.md)** for the full,
canonical description (rationale, API, config, rebuild/deploy), including the
DICOMweb nested-text serialization fix shipped in the same image.

## Why this exists

The upstream indexer's scan loop removes index entries whose backing files are
missing on disk — incompatible with the `cold_path_cache` workflow, where loose
DICOMs are legitimately evicted (kept as `*.tar.zst` archives) and restored on
demand. `RemoveMissingFiles: false` skips that cleanup pass so the index stays
stable across evict/warm cycles; the scoped scan endpoint registers new data
per case without a continuous whole-tree scan. `RemoveMissingFiles` defaults to
`true` (fully backward-compatible with upstream behavior).

Full rationale, API, and change sites: [PATCHES.md](PATCHES.md). Grep for
`SSC fork` in `src/Sources/` to find the exact edits.

Upstream source: `hg clone https://orthanc.uclouvain.be/hg/orthanc-indexer/`

---

## Build

The Dockerfile compiles the Folder Indexer and patched DICOMweb 1.22 in Ubuntu
25.10 build stages, then layers both plugins onto the digest-pinned Orthanc image.
The DICOMweb source archive is checksum-verified and its upstream unit tests run
during the build. The default final stage includes official OHIF plugin 1.8 (viewer 3.12.0).

```bash
cd orthanc-indexer-patched
docker build -t ssc-orthanc:indexer-build-check .
python tests/check_dicomweb_sequences.py --image ssc-orthanc:indexer-build-check --expect-ohif-plugin 1.8
```

The build-check image has a separate local tag. Check its current size
with `docker image inspect ssc-orthanc:indexer-build-check --format '{{.Size}}'`.

**ABI note:** the builder base must match the runtime image's OS, because
the plugin dynamically links against `libjsoncpp`, `libboost_*`, etc. If you
bump `orthancteam/orthanc:latest` to a new Ubuntu release, update the
`FROM` line in the `builder` stage of `Dockerfile` accordingly. Check with:

```bash
docker run --rm --entrypoint cat orthancteam/orthanc:latest /etc/os-release
```

---

## Upgrade and deploy

Follow the [OHIF and Orthanc qualification runbook](../docs/operations/upgrading_dependencies.md#qualify-ohif-and-orthanc-independently) for retained image tags, synthetic staging, acceptance checks, backup and promotion. The stable-plugin viewer candidate uses `Dockerfile.ohif`; the separate server candidate uses `build-server-candidate.sh`. The running cold-storage configuration requires an idle continuous monitor, scoped scans and `RemoveMissingFiles: false`.

## Portability

This fork is designed to be dropped into other deployments that need cold
storage with Orthanc. To transplant it:

1. Copy the `src/` directory and this `Dockerfile` to the target host
2. Build: `docker build -t <your-tag>:patched-indexer .`
3. In your target stack's Orthanc config, set `Indexer.RemoveMissingFiles: false`
4. Point your compose/kustomize/helm to the new image tag

The patch itself is ~15 lines and is trivial to port to newer upstream releases.

---

## License

The upstream plugin is GPL-3.0-or-later. This fork retains that license.
