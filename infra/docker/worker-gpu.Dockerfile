# worker-gpu role (docs/GPU_WORKER.md): the SAM2, Real-ESRGAN and OpenCLIP child processes on CUDA.
# No database credentials, no storage, no internet at runtime: typed requests and results travel
# through Redis, and every result is validated again by the requesting worker.

# --- Shared CUDA base: keep this block byte-identical in comfy.Dockerfile (one stored layer). ---
FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS cuda-base
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/studio/bin:$PATH
COPY requirements-cuda.lock /tmp/locks/requirements-cuda.lock
RUN python -m venv /opt/studio \
    && /opt/studio/bin/pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cu128 \
       -r /tmp/locks/requirements-cuda.lock
# --- End of the shared CUDA base. ---

FROM cuda-base
COPY requirements-gpu.lock /tmp/locks/requirements-gpu.lock
RUN /opt/studio/bin/pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cu128 \
       -r /tmp/locks/requirements-gpu.lock \
    # The source tree is importable by every interpreter launch, including the sanitized children.
    && echo /app > /opt/studio/lib/python3.12/site-packages/studio-app.pth \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0750 /cache
ENV STUDIO_WORKER_ROLE=gpu \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility
WORKDIR /app
COPY backend/ backend/
COPY workers/ workers/
COPY storage/ storage/
USER 10001:10001
CMD ["python", "-m", "workers.serve", "gpu"]
