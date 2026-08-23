# Internal borg-server image build recipe.
#
# This image is built and pushed to registry.spbnix.com/infra/borg-server:<tag>
# because Borg upstream does not ship an official `sshd + borg serve` server
# container (https://github.com/borgbackup/borg/issues/4364).
#
# The chart at charts/borg-server/ renders the manifest that runs this
# image; this Dockerfile is the *runtime contract* that image must satisfy.
#
# Required image contract (consumed by charts/borg-server):
#   * /usr/sbin/sshd  (openssh-server)
#   * /usr/bin/borg   (borg 1.4.x, exactly the version in the ARGs)
#   * /bin/sh         (POSIX shell)
#   * A non-root user `borg` (UID 1000, GID 1000) with $HOME=/home/borg
#   * /home/borg/.ssh is a directory; the chart mounts the
#     authorized-keys Secret as a READ-ONLY volume at exactly this
#     path (projecting only the authorized_keys key). The directory
#     itself is owned by UID 1000 so the kubelet can mount over it,
#     but the Secret volume's read-only nature is the real
#     access-control boundary. Operators do not need to write to
#     /home/borg/.ssh in the running container.
#
# Build and push:
#   podman build \
#     --build-arg BORG_VERSION=1.4.5 \
#     --build-arg IMAGE_TAG=1.4.5-1 \
#     -t registry.spbnix.com/infra/borg-server:1.4.5-1 .
#   podman push registry.spbnix.com/infra/borg-server:1.4.5-1
#
# Verify:
#   podman run --rm registry.spbnix.com/infra/borg-server:1.4.5-1 borg --version
#   podman run --rm registry.spbnix.com/infra/borg-server:1.4.5-1 sshd -t -f /etc/ssh/sshd_config
#
ARG BORG_VERSION=1.4.5
ARG IMAGE_TAG=1.4.5-1

FROM debian:12-slim

ARG BORG_VERSION

# System packages. openssh-server is the only piece of server software;
# everything else is needed for borgbackup's pip install to compile.
# We do not install `borg` from apt because the version there lags.
# - libfuse-dev, fuse3, libfuse2: needed for llfuse (Borg mount support).
# - liblz4-dev, libzstd-dev: optional compression backends for Borg.
# - libacl1-dev, libxxhash-dev: extra Borg compile-time deps.
# - gcc, pkg-config: build toolchain.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        openssh-server \
        openssh-client \
        python3 \
        python3-dev \
        python3-pip \
        python3-venv \
        python3-wheel \
        libssl-dev \
        liblz4-dev \
        libzstd-dev \
        libacl1-dev \
        libxxhash-dev \
        gcc \
        pkg-config \
    && rm -rf /var/lib/apt/lists/*

# Borg 1.4.x via pip. Pin exactly to the version this chart was built for.
# BORG_VERSION is pinned to 1.4.5; any drift here must be reflected in
# charts/borg-server/values.yaml borg.version and Chart.yaml appVersion.
#
# borgbackup ships a manylinux wheel for common platforms; we use it
# when available and fall back to a source build.
#
# NOTE: llfuse is intentionally NOT installed. It is only required for
# `borg mount` on a client, not for `borg serve` on the server. Keeping
# the server image FUSE-free reduces the attack surface and avoids
# long in-container compiles of llfuse.
RUN pip install --no-cache-dir --break-system-packages \
        --only-binary=:all: \
        "borgbackup==${BORG_VERSION}" \
    || pip install --no-cache-dir --break-system-packages \
        "borgbackup==${BORG_VERSION}" \
    && borg --version

# Create the non-root user. UID/GID 1000 matches the chart's
# podSecurityContext.runAsUser / runAsGroup.
RUN groupadd -g 1000 borg \
    && useradd  -u 1000 -g 1000 -d /home/borg -m -s /bin/sh borg \
    && mkdir -p /home/borg/.ssh \
    && chmod 0700 /home/borg/.ssh \
    && chown -R borg:borg /home/borg

# sshd runtime directory; the chart mounts an emptyDir here too, but
# the path must exist at build time for sshd to start cleanly.
RUN mkdir -p /var/run/sshd \
    && chmod 0755 /var/run/sshd

# Remove the default sshd_config; the chart mounts its own via ConfigMap.
# We keep /etc/ssh as a directory but the config file is replaced at runtime.
RUN rm -f /etc/ssh/sshd_config

# sshd will be exec'd by the chart's entrypoint wrapper.
EXPOSE 2222

# No CMD. The chart's StatefulSet specifies the container command
# explicitly (sshd -D -e -f <config>) so we don't bake one in here.
