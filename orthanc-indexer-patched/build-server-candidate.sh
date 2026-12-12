#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
exec docker build --target patched-core --no-cache \
  --build-arg BUILDER_IMAGE=ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd \
  --build-arg RUNTIME_IMAGE=orthancteam/orthanc@sha256:25738bcd515926ac8d33cacf09729a410a32c0a65d6cb8e61bd86fce81a4cd30 \
  --build-arg INDEXER_FRAMEWORK_VERSION=1.13.0 \
  --build-arg DICOMWEB_VERSION=1.24 \
  --build-arg DICOMWEB_SHA256=eacf9677cf9af0d19d7717fdd66b93c2e018cd9d97be7a64bc2b1d189c169ad0 \
  -t ssc-orthanc:server-1.13.1-candidate .
