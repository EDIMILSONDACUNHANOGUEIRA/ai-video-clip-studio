# io role (docs/SERVICE_SPLIT.md): link imports and external asset providers. The only worker
# with internet access and provider API keys. Node runs yt-dlp's JavaScript challenges.
FROM node:24.19.0-bookworm-slim@sha256:a9f5f7c91a432850b2a8a7797adf5eadb6c733ceed61167806cee7ea7fbc29df AS node

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS python-deps
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/studio
COPY requirements.lock /tmp/locks/
RUN /opt/studio/bin/pip install --require-hashes -r /tmp/locks/requirements.lock \
    && echo /app > /opt/studio/lib/python3.12/site-packages/studio-app.pth

FROM python:3.12.15-slim-bookworm@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PATH=/opt/studio/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin studio \
    && install -d -o studio -g studio -m 0700 /var/lib/studio/media \
    && install -d -o studio -g studio -m 0700 /var/lib/studio/fetch
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=python-deps /opt/studio /opt/studio
WORKDIR /app
COPY backend/ backend/
COPY workers/ workers/
COPY storage/ storage/
USER 10001:10001
CMD ["python", "-m", "workers.serve", "io"]
