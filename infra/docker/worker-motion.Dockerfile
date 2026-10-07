# worker-motion: renders the fixed HyperFrames templates (workers/motion/templates) into
# transparent overlays for the FFmpeg renderer. No database credentials, no internet at runtime
# (internal network only), non-root, read-only root filesystem. docs/MOTION_HYPERFRAMES.md
FROM node:24.19.0-bookworm-slim@sha256:a9f5f7c91a432850b2a8a7797adf5eadb6c733ceed61167806cee7ea7fbc29df AS node

# HyperFrames 0.8.117 (Apache-2.0) and its exact dependency tree, integrity-checked by npm ci.
# Lifecycle scripts are disabled; platform binaries come from the locked optional packages.
FROM node AS hyperframes
WORKDIR /opt/hyperframes
COPY infra/motion/package.json infra/motion/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund && npm cache clean --force

# chrome-headless-shell from Google's Chrome for Testing, the version HyperFrames 0.8.117
# manages, verified against the SHA-256 recorded when it was first downloaded.
FROM node AS chrome
ARG CHROME_VERSION=152.0.7977.30
ARG CHROME_SHA256=1b150320178ecabe39726bcf3198ebb896ba2b7a07d870db1710914c42d55221
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && curl -fsSL -o /tmp/chrome-headless-shell.zip \
       "https://storage.googleapis.com/chrome-for-testing-public/${CHROME_VERSION}/linux64/chrome-headless-shell-linux64.zip" \
    && echo "${CHROME_SHA256}  /tmp/chrome-headless-shell.zip" | sha256sum -c - \
    && unzip -q /tmp/chrome-headless-shell.zip -d /opt \
    && rm /tmp/chrome-headless-shell.zip

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS python-deps
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements-motion.lock /tmp/requirements-motion.lock
RUN python -m venv /opt/studio \
    && /opt/studio/bin/pip install --require-hashes -r /tmp/requirements-motion.lock

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/studio/bin:$PATH \
    PYTHONPATH=/app \
    STUDIO_WORKER_ROLE=motion
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
       libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 \
       libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 \
       libasound2 libdbus-1-3 libexpat1 libxshmfence1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0700 /var/lib/studio/media
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=hyperframes /opt/hyperframes /opt/hyperframes
COPY --from=chrome /opt/chrome-headless-shell-linux64 /opt/chrome-headless-shell-linux64
COPY --from=python-deps /opt/studio /opt/studio
# Fail the build if the browser misses a shared library.
RUN if ldd /opt/chrome-headless-shell-linux64/chrome-headless-shell | grep "not found"; then exit 1; fi
WORKDIR /app
# Only what the motion role imports: no API, media pipeline, ASR, vision, docs, tests or web.
COPY backend/__init__.py backend/
COPY backend/core/__init__.py backend/core/errors.py backend/core/observability.py backend/core/
COPY storage/ storage/
COPY workers/__init__.py workers/queue.py workers/celery_app.py workers/serve.py workers/heartbeat.py workers/
COPY workers/tasks/__init__.py workers/tasks/motion.py workers/tasks/motion_entry.py workers/tasks/
COPY workers/motion/ workers/motion/
COPY workers/captions/fonts/ workers/captions/fonts/
USER 10001:10001
CMD ["python", "-m", "workers.serve", "motion"]
