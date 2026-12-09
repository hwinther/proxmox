# syntax=docker/dockerfile:1
#
# Polls DIY ESP devices over HTTP, republishes to MQTT (HA Discovery) and exposes /metrics.
# See clusters/production/apps/esp-poller-production/ for the deployment.
#
# Runtime is Chainguard's Wolfi-based python: no shell or package manager, rebuilt daily on the
# current upstream CPython. Both Debian-based options carried long lists of "won't fix" CVEs:
# python:3.13-slim in unused userland (util-linux, perl, tar, ncurses), and distroless python in
# Debian's older python3.13 and krb5.
#
# Updates: Dependabot bumps both digests; .github/workflows/build-esp-poller.yml builds and scans the
# PR, and an esp-poller-v* tag publishes the image.
# The free tier only publishes `latest`, so the Python minor can move with a digest bump. The
# builder is `latest-dev` (same Python plus pip and a shell), and the two images have to be bumped
# together so the packages pip installs match the runtime's Python.

FROM cgr.dev/chainguard/python:latest-dev@sha256:4ce2a816a359b0fd231a23361edaa15284143d2209bfc3e85ea4fca8a4dfc8d5 AS builder
ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# The -dev image runs as nonroot (65532); root is only needed to write /deps.
USER root
WORKDIR /build
COPY requirements.txt .
# --target gives a plain directory that the runtime picks up through PYTHONPATH. Not
# --only-binary: `latest` can be a Python that PyYAML has no wheel for yet (3.15 at the switch),
# and its sdist then builds the pure-Python fallback, fine for reading devices.yaml once.
RUN pip install --target=/deps --prefer-binary -r requirements.txt

FROM cgr.dev/chainguard/python:latest@sha256:132d5a4bcae283946e429b5f727acd8e13188c56d8cc0dc86a9c4e4c7be50797 AS final
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/deps

COPY --from=builder /deps /app/deps
COPY poller.py /app/poller.py

# Non-root uid/gid baked in so the deployment can drop:[ALL] capabilities. The image has no
# useradd; Python doesn't need a passwd entry for the uid.
USER 1888:1888
WORKDIR /app
EXPOSE 9100
ENTRYPOINT ["/usr/bin/python", "/app/poller.py"]
