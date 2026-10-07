# worker-cpu role (docs/SERVICE_SPLIT.md): FFmpeg pipeline, faster-whisper, scenes, audio,
# MediaPipe/OpenCLIP/SAM2 on CPU and the renderer. Runs as `worker` (role cpu, default) and
# `io_worker` (role cpu-light). No API server, docs, tests or web in the image.
FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS python-deps
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/studio
# Lock files only: code, docs or packaging metadata never invalidate the dependency layers.
COPY requirements.lock /tmp/locks/
RUN /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements.lock
COPY requirements-editor.lock /tmp/locks/
ARG STUDIO_INSTALL_EDITOR_DEPS=false
RUN if [ "$STUDIO_INSTALL_EDITOR_DEPS" = "true" ]; then \
      /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements-editor.lock; \
    elif [ "$STUDIO_INSTALL_EDITOR_DEPS" != "false" ]; then exit 1; fi
COPY requirements-vision.lock requirements-mediapipe.lock requirements-segmentation.lock /tmp/locks/
ARG STUDIO_INSTALL_VISION_DEPS=false
ARG STUDIO_INSTALL_PROFESSIONAL_DEPS=false
RUN if [ "$STUDIO_INSTALL_VISION_DEPS" = "true" ]; then \
      /opt/studio/bin/pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu \
        -r /tmp/locks/requirements-vision.lock \
      && /opt/studio/bin/pip install --no-deps --require-hashes -r /tmp/locks/requirements-mediapipe.lock; \
    elif [ "$STUDIO_INSTALL_VISION_DEPS" != "false" ]; then exit 1; fi
RUN if [ "$STUDIO_INSTALL_PROFESSIONAL_DEPS" = "true" ] && [ "$STUDIO_INSTALL_VISION_DEPS" = "true" ]; then \
      /opt/studio/bin/pip install --require-hashes --no-build-isolation -r /tmp/locks/requirements-segmentation.lock; \
    elif [ "$STUDIO_INSTALL_PROFESSIONAL_DEPS" != "false" ]; then exit 1; fi \
    # The source tree is importable by every interpreter launch, including sanitized subprocesses.
    && echo /app > /opt/studio/lib/python3.12/site-packages/studio-app.pth

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH=/opt/studio/bin:$PATH \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=1 \
    STUDIO_ASR_MODEL_PATH=/models/tiny
ARG STUDIO_INSTALL_VISION_DEPS=false
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates fonts-dejavu-core \
    && if [ "$STUDIO_INSTALL_VISION_DEPS" = "true" ]; then \
         apt-get install -y --no-install-recommends libportaudio2 libegl1 libgles2 libvulkan1; \
       fi \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0700 /var/lib/studio/media
COPY --from=python-deps /opt/studio /opt/studio
WORKDIR /app
COPY backend/ backend/
COPY workers/ workers/
COPY storage/ storage/
COPY assets/ assets/
USER 10001:10001
CMD ["python", "-m", "workers.serve", "cpu"]
