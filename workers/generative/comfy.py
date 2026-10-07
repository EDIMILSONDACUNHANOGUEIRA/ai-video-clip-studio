"""HTTP client for the isolated ComfyUI service (internal network only).

The base URL comes from configuration; requests never follow redirects or use proxy settings, and
every response is size-bounded. Graphs come only from ``workers.generative.workflows``.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

FOLDERS = {"diffusion_models", "text_encoders", "vae", "clip_vision", "checkpoints", "loras"}
NAME = re.compile(r"^[A-Za-z0-9._-]{1,200}$")
VIDEO = re.compile(r"^[A-Za-z0-9._/-]{1,240}\.(mp4|webm|mov)$")
MAX_JSON_BYTES = 32 * 1024 * 1024


class ComfyError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ComfyClient:
    def __init__(self, base_url: str, *, timeout: float = 15, transport=None):
        parts = urlsplit(base_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.path not in {"", "/"} or parts.query:
            raise ComfyError("COMFY_URL_INVALID")
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
                                  follow_redirects=False, trust_env=False)

    def close(self):
        self._http.close()

    def _json(self, method: str, path: str, **kwargs):
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise ComfyError("COMFY_UNREACHABLE") from None
        if response.status_code >= 400 or len(response.content) > MAX_JSON_BYTES:
            raise ComfyError("COMFY_REQUEST_REJECTED")
        try:
            return response.json()
        except ValueError:
            raise ComfyError("COMFY_RESPONSE_INVALID") from None

    def system(self) -> dict:
        return self._json("GET", "/system_stats")

    def object_info(self) -> dict:
        return self._json("GET", "/object_info")

    def models(self, folder: str) -> list[str]:
        if folder not in FOLDERS:
            raise ComfyError("COMFY_FOLDER_INVALID")
        value = self._json("GET", f"/models/{folder}")
        return [name for name in value if isinstance(name, str)] if isinstance(value, list) else []

    def upload_image(self, content: bytes, *, mime: str) -> str:
        if mime not in {"image/png", "image/jpeg"}:
            raise ComfyError("COMFY_IMAGE_INVALID")
        name = f"studio-{uuid4().hex}.{'png' if mime == 'image/png' else 'jpg'}"
        value = self._json("POST", "/upload/image", files={"image": (name, content, mime)},
                           data={"type": "input", "overwrite": "false"})
        stored = value.get("name") if isinstance(value, dict) else None
        if not isinstance(stored, str) or not NAME.fullmatch(stored) or value.get("subfolder"):
            raise ComfyError("COMFY_UPLOAD_INVALID")
        return stored

    def submit(self, graph: dict) -> str:
        value = self._json("POST", "/prompt", json={"prompt": graph, "client_id": uuid4().hex})
        prompt_id = value.get("prompt_id") if isinstance(value, dict) else None
        if not isinstance(prompt_id, str) or not NAME.fullmatch(prompt_id) or value.get("node_errors"):
            raise ComfyError("COMFY_PROMPT_REJECTED")
        return prompt_id

    def wait(self, prompt_id: str, *, deadline: float, check=lambda: None, poll=2.0, clock=time.monotonic,
             sleep=time.sleep) -> dict:
        """The finished prompt's outputs; interrupts ComfyUI when the deadline passes."""
        while True:
            check()
            history = self._json("GET", f"/history/{prompt_id}")
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if isinstance(entry, dict):
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise ComfyError("COMFY_EXECUTION_FAILED")
                if status.get("completed"):
                    return entry.get("outputs") or {}
            if clock() >= deadline:
                self.interrupt()
                raise ComfyError("COMFY_TIMEOUT")
            sleep(poll)

    def video_output(self, outputs: dict, *, max_bytes: int) -> bytes:
        for node in outputs.values():
            for key in ("images", "videos", "gifs"):
                for item in (node or {}).get(key, []) if isinstance(node, dict) else []:
                    name, subfolder = item.get("filename"), item.get("subfolder", "")
                    if isinstance(name, str) and VIDEO.fullmatch(f"{subfolder}/{name}".strip("/")) and item.get("type") == "output":
                        return self._file(name, subfolder, max_bytes)
        raise ComfyError("COMFY_OUTPUT_MISSING")

    def _file(self, name: str, subfolder: str, max_bytes: int) -> bytes:
        try:
            with self._http.stream("GET", "/view", params={"filename": name, "subfolder": subfolder, "type": "output"}) as response:
                if response.status_code != 200:
                    raise ComfyError("COMFY_OUTPUT_MISSING")
                content = b""
                for chunk in response.iter_bytes():
                    content += chunk
                    if len(content) > max_bytes:
                        raise ComfyError("COMFY_OUTPUT_TOO_LARGE")
                return content
        except httpx.HTTPError:
            raise ComfyError("COMFY_UNREACHABLE") from None

    def interrupt(self):
        try:
            self._http.post("/interrupt")
            self._http.post("/free", json={"unload_models": True, "free_memory": True})
        except httpx.HTTPError:
            pass
