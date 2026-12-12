# Custom Orthanc image with a patched Folder Indexer plugin.
#
# The patch adds a `RemoveMissingFiles` config flag to the indexer. When set
# to `false`, the plugin skips the deleted-file cleanup pass, keeping files in
# Orthanc's index even when they disappear from disk. This is required for the
# `cold_path_cache` workflow where DICOM files are temporarily evicted and
# later restored to their original paths.
#
# Upstream source: https://orthanc.uclouvain.be/hg/orthanc-indexer/

# ---------------------------------------------------------------------------
# Stage 1: build the patched plugin
#
# NOTE: must match the runtime Orthanc image's OS so that libjsoncpp / libboost
# ABIs line up. The deployed 1.12.10 image uses Ubuntu 25.10.
# ---------------------------------------------------------------------------
ARG BUILDER_IMAGE=ubuntu:25.10
ARG RUNTIME_IMAGE=orthancteam/orthanc@sha256:a055ccd31f7cd1e45ce98912e1c6e8e83b6a8f262f5b8fe6c88e2b6cd060fc57
FROM ${BUILDER_IMAGE} AS builder

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential \
      cmake \
      ca-certificates \
      mercurial \
      patch \
      unzip \
      libboost-filesystem-dev \
      libboost-thread-dev \
      libboost-regex-dev \
      libboost-iostreams-dev \
      libboost-locale-dev \
      libboost-system-dev \
      libboost-date-time-dev \
      libjsoncpp-dev \
      libsqlite3-dev \
      libssl-dev \
      libcrypto++-dev \
      libpugixml-dev \
      libuuid1 \
      uuid-dev \
      zlib1g-dev \
      libdcmtk-dev \
      libwrap0-dev \
      libcharls-dev \
      liblua5.3-dev \
      libjpeg-dev \
      libpng-dev \
      libcivetweb-dev \
      libprotobuf-dev protobuf-compiler \
      libgtest-dev \
      python3 \
    && rm -rf /var/lib/apt/lists/*

COPY src/ /src/
WORKDIR /build

# Compile the vendored source with a released framework and the embedded 1.9 SDK.
ARG INDEXER_FRAMEWORK_VERSION=1.12.10
RUN cmake /src \
      -DCMAKE_BUILD_TYPE=Release \
      -DALLOW_DOWNLOADS=ON \
      -DSTATIC_BUILD=OFF \
      -DUSE_SYSTEM_ORTHANC_SDK=OFF \
      -DORTHANC_FRAMEWORK_VERSION=${INDEXER_FRAMEWORK_VERSION} \
      -DORTHANC_PLUGIN_VERSION=1.1.0 \
      -DBUILD_UNIT_TESTS=OFF \
    && make -j4 OrthancIndexer \
    && ls -l libOrthancIndexer.so \
    && strip libOrthancIndexer.so

# Preserve the deployed DICOMweb version, with a narrow QIDO sequence fix.
FROM builder AS dicomweb-builder
ARG DICOMWEB_VERSION=1.22
ARG DICOMWEB_SHA256=6c0fccf0b7d4abc983b1c2664a8fc267772cc1617c411d17c96f60fed54dafb7
ADD https://orthanc.uclouvain.be/downloads/sources/orthanc-dicomweb/OrthancDicomWeb-${DICOMWEB_VERSION}.tar.gz /tmp/dicomweb.tar.gz
RUN echo "${DICOMWEB_SHA256}  /tmp/dicomweb.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/dicomweb.tar.gz -C /tmp
COPY dicomweb/too-long-sequence.patch /tmp/too-long-sequence.patch
RUN cd /tmp/OrthancDicomWeb-${DICOMWEB_VERSION} && patch -p1 < /tmp/too-long-sequence.patch
WORKDIR /dicomweb-build
RUN cmake /tmp/OrthancDicomWeb-${DICOMWEB_VERSION} \
      -DCMAKE_BUILD_TYPE=Release \
      -DALLOW_DOWNLOADS=ON \
      -DSTATIC_BUILD=OFF \
      -DUSE_SYSTEM_ORTHANC_SDK=OFF \
    && make -j4 OrthancDicomWeb UnitTests \
    && ./UnitTests \
    && strip libOrthancDicomWeb.so

# ---------------------------------------------------------------------------
# Stage 2: overlay the patched plugin onto the official Orthanc image
# ---------------------------------------------------------------------------
# Pinned by digest for reproducibility (see maintenance workstream 02). To
# qualify a new runtime, retain the deployed image first. Inspect a release with
#   docker image inspect orthancteam/orthanc:<tag> --format '{{index .RepoDigests 0}}'
# and supply its digest as RUNTIME_IMAGE. Also update the builder Ubuntu version
# (currently 25.10) if the base OS changes.
FROM ${RUNTIME_IMAGE} AS patched-core

COPY --from=builder /build/libOrthancIndexer.so \
     /usr/share/orthanc/plugins/libOrthancIndexer.so

COPY --from=dicomweb-builder /dicomweb-build/libOrthancDicomWeb.so \
     /usr/share/orthanc/plugins-available/libOrthancDicomWeb.so

# Fresh installs use the same official OHIF 1.8 (viewer 3.12.0) donor as Dockerfile.ohif.
FROM orthancteam/orthanc@sha256:9663604166fd6ba9b9e054b7a92d12945f14e1b8367725cd3c63e806901b8b4e AS viewer
FROM patched-core
COPY --from=viewer /usr/share/orthanc/plugins-available/libOrthancOHIF.so /usr/share/orthanc/plugins-available/libOrthancOHIF.so
