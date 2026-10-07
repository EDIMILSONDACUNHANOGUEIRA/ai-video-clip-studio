# comfy service (docs/GENERATIVE_COMFYUI.md): ComfyUI v0.39.0 (GPL-3.0) as an isolated HTTP service for
# the Studio's approved workflows. Offline, no API/partner nodes, no custom nodes, no Manager, no
# metadata in outputs; models are mounted read-only and everything it writes lives in /tmp.

# --- Shared CUDA base: keep this block byte-identical in worker-gpu.Dockerfile (one stored layer). ---
FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS cuda-base
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/studio/bin:$PATH
COPY requirements-cuda.lock /tmp/locks/requirements-cuda.lock
RUN python -m venv /opt/studio \
    && /opt/studio/bin/pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cu128 \
       -r /tmp/locks/requirements-cuda.lock
# --- End of the shared CUDA base. ---

# ComfyUI source, verified against the SHA-256 recorded when v0.39.0 was pinned.
FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS comfy-source
ARG COMFYUI_VERSION=0.39.0
ARG COMFYUI_SHA256=095d95805bdf36e73bbd15d6d2ee15fa627708679a2e67b5f467db4c57e7ff0a
RUN python - <<'PY'
import hashlib, io, os, tarfile, urllib.request
version, expected = os.environ["COMFYUI_VERSION"], os.environ["COMFYUI_SHA256"]
url = f"https://github.com/Comfy-Org/ComfyUI/archive/refs/tags/v{version}.tar.gz"
data = urllib.request.urlopen(url, timeout=300).read()
if hashlib.sha256(data).hexdigest() != expected:
    raise SystemExit("ComfyUI source checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
    archive.extractall("/opt", filter="data")
os.rename(f"/opt/ComfyUI-{version}", "/opt/comfyui")
PY

FROM cuda-base
COPY requirements-comfy.lock /tmp/locks/requirements-comfy.lock
RUN /opt/studio/bin/pip install --require-hashes --extra-index-url https://download.pytorch.org/whl/cu128 \
       -r /tmp/locks/requirements-comfy.lock \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0750 /cache
COPY --from=comfy-source /opt/comfyui /opt/comfyui
ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    DO_NOT_TRACK=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility
WORKDIR /opt/comfyui
USER 10001:10001
EXPOSE 8188
# The entrypoint keeps writable state in /tmp; the read-only models live in /models/comfy.
ENTRYPOINT ["sh", "-ec", "mkdir -p /tmp/comfy/input /tmp/comfy/output /tmp/comfy/temp /tmp/comfy/user && exec python main.py \"$@\"", "comfy"]
CMD ["--listen", "0.0.0.0", "--port", "8188", "--offline", "--disable-api-nodes", "--disable-partner-nodes", \
     "--disable-all-custom-nodes", "--disable-metadata", "--disable-auto-launch", "--dont-print-server", \
     "--max-upload-size", "16", "--input-directory", "/tmp/comfy/input", "--output-directory", "/tmp/comfy/output", \
     "--temp-directory", "/tmp/comfy/temp", "--user-directory", "/tmp/comfy/user", \
     "--database-url", "sqlite:////tmp/comfy/user/comfyui.db", "--models-directory", "/models/comfy"]
