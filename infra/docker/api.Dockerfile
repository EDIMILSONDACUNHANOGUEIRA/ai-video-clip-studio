# api role (docs/SERVICE_SPLIT.md): FastAPI, database, queues, signed URLs and SSE.
# No FFmpeg, ASR, vision, media decoding or downloads; uploaded music is validated by the
# cpu-light worker. STUDIO_INSTALL_TEST_DEPS=true builds the test variant used by
# scripts/run_integration.py (full worker lock, dev tools, FFmpeg, tests).
ARG STUDIO_INSTALL_TEST_DEPS=false

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS python-deps
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/studio
# Lock files only: code, docs or packaging metadata never invalidate the dependency layers.
COPY requirements-api.lock /tmp/locks/
RUN /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements-api.lock
COPY requirements-editor.lock /tmp/locks/
ARG STUDIO_INSTALL_EDITOR_DEPS=false
RUN if [ "$STUDIO_INSTALL_EDITOR_DEPS" = "true" ]; then \
      /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements-editor.lock; \
    elif [ "$STUDIO_INSTALL_EDITOR_DEPS" != "false" ]; then exit 1; fi
COPY requirements.lock requirements-dev.lock /tmp/locks/
ARG STUDIO_INSTALL_TEST_DEPS
RUN if [ "$STUDIO_INSTALL_TEST_DEPS" = "true" ]; then \
      /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements.lock \
      && /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements-dev.lock; \
    elif [ "$STUDIO_INSTALL_TEST_DEPS" != "false" ]; then \
      echo "STUDIO_INSTALL_TEST_DEPS must be true or false" >&2; exit 1; \
    fi \
    # The source tree is importable by every interpreter launch, including sanitized subprocesses.
    && echo /app > /opt/studio/lib/python3.12/site-packages/studio-app.pth

# Runtime sources only; the test variant adds the tests and helper scripts.
FROM scratch AS sources-false
COPY alembic.ini /alembic.ini
COPY backend/ /backend/
COPY workers/ /workers/
COPY storage/ /storage/
COPY assets/ /assets/

FROM sources-false AS sources-true
COPY pyproject.toml /pyproject.toml
COPY tests/ /tests/
COPY scripts/ /scripts/

FROM sources-${STUDIO_INSTALL_TEST_DEPS} AS sources

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH=/opt/studio/bin:$PATH \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=1
ARG STUDIO_INSTALL_TEST_DEPS
RUN if [ "$STUDIO_INSTALL_TEST_DEPS" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
      && rm -rf /var/lib/apt/lists/*; \
    fi \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0700 /var/lib/studio/media /var/lib/studio/uploads \
    # Cache volumes of the model manager role take this ownership when first created.
    && install -d -o studio -g studio -m 0750 /cache /cache/models /cache/gpu /cache/comfy
COPY --from=python-deps /opt/studio /opt/studio
WORKDIR /app
COPY --from=sources / /app/
USER 10001:10001
EXPOSE 8000
CMD ["sh", "-ec", "alembic upgrade head && exec uvicorn backend.api.main:app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log"]
