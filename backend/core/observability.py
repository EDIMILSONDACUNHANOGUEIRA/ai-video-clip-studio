"""Logs (docs/CLOUD_MODE.md).

"text" keeps a plain line per message; "json" (the cloud default) writes one JSON object per line
with job_id, user_id, project_id, worker, phase, duration_ms, provider, model and status when known.
In both formats secrets never reach the output: the configured secret values, bearer tokens,
password/token/key assignments, credentials inside URLs and signed-URL parameters are replaced,
and tracebacks (which can hold paths or connection strings) are reduced to the error type.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
from datetime import UTC, datetime

FIELDS = ("job_id", "user_id", "project_id", "worker", "phase", "duration_ms", "provider", "model", "status")
EVENTS = "studio.events"
_context: contextvars.ContextVar[dict] = contextvars.ContextVar("studio_log_context", default={})  # noqa: B039
PATTERNS = (
    (re.compile(r"(/v1/(?:storage/(?:uploads|downloads)|retention/bundles)/)[A-Za-z0-9_-]{50,2048}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{6,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|authorization|cookie)"
                r"(\"?\s*[=:]\s*\"?)([^\s,;&\"'}]+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1[REDACTED]@"),
    (re.compile(r"(?i)([?&](?:x-amz-[a-z-]+|signature|sig|token|key|expires)=)[^&\s\"]+"), r"\1[REDACTED]"),
)


def bind(**values) -> None:
    """Attach known fields to every log line of the current job/request (unknown keys ignored)."""
    current = dict(_context.get())
    for key, value in values.items():
        if key in FIELDS and value is not None:
            current[key] = value if isinstance(value, (int, float)) else str(value)[:120]
    _context.set(current)


def clear() -> None:
    _context.set({})


class Redactor(logging.Filter):
    def __init__(self, secrets=()):
        super().__init__()
        self.secrets = sorted({value for value in secrets if isinstance(value, str) and len(value) >= 6},
                              key=len, reverse=True)

    def scrub(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        for pattern, replacement in PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken format string must not break logging
            message = str(record.msg)
        record.msg, record.args = self.scrub(message), None
        if record.exc_info and record.exc_info[0] is not None:
            record.error_type = record.exc_info[0].__name__
            record.exc_info = record.exc_text = None
        return True


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": datetime.fromtimestamp(record.created, UTC).isoformat(), "level": record.levelname.lower(),
                   "logger": record.name, "service": self.service, "message": record.getMessage()}
        payload.update(_context.get())
        for key in (*FIELDS, "error_type"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False, default=str)


def secret_values(settings) -> list[str]:
    from pydantic import SecretStr

    values = []
    for name in type(settings).model_fields:
        value = getattr(settings, name, None)
        if isinstance(value, SecretStr):
            values.append(value.get_secret_value())
    return values


def log_format(settings) -> str:
    """The API/cpu settings know the mode; the slimmer worker settings read the same variables."""
    import os

    value = getattr(settings, "effective_log_format", None) or os.environ.get("STUDIO_LOG_FORMAT")
    if value in {"text", "json"}:
        return value
    return "json" if os.environ.get("STUDIO_DEPLOYMENT_MODE") == "cloud" else "text"


def configure_logging(settings, service: str) -> logging.Handler:
    """One stderr handler on the root logger, replacing any previous one from this function."""
    redactor = Redactor(secret_values(settings))
    handler = logging.StreamHandler()
    handler.addFilter(redactor)
    json_format = log_format(settings) == "json"
    handler.setFormatter(JsonFormatter(service) if json_format else logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    handler._studio = True  # noqa: SLF001 - marks the handler this function owns
    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, "_studio", False):
            root.removeHandler(existing)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.WARNING:
        root.setLevel(logging.WARNING)
    logging.getLogger(EVENTS).setLevel(logging.INFO)  # job lifecycle lines, never request bodies
    if json_format:
        for name in ("uvicorn", "uvicorn.error"):
            logger = logging.getLogger(name)
            logger.handlers.clear()
            logger.propagate = True
    return handler
