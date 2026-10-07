"""The only data that crosses from the renderer to the motion worker: a template name and
validated text, colors and timings. Never HTML, paths, storage keys or commands."""

import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

HexColor = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
FPS = 30
WIDTH, HEIGHT = 1080, 1920


def _plain(value: str) -> str:
    # Same rule as the brand kit: no control characters or markup delimiters.
    if any(ord(c) < 32 or ord(c) == 127 or c in "{}<>\\" for c in value):
        raise ValueError("Expected plain text without markup")
    return value


class LowerThirdVariables(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    title: str = Field(min_length=1, max_length=60)
    subtitle: str = Field(default="", max_length=60)
    text_color: HexColor
    accent_color: HexColor

    _plain = field_validator("title", "subtitle")(_plain)


class MotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: Literal["motion-request-v1"] = "motion-request-v1"
    template: Literal["lower-third-v1"] = "lower-third-v1"
    variables: LowerThirdVariables
    duration_us: int = Field(ge=2_000_000, le=6_000_000)
    width: Literal[1080] = WIDTH
    height: Literal[1920] = HEIGHT
    fps: Literal[30] = FPS

    @property
    def frame_count(self) -> int:
        return round(self.duration_us * FPS / 1_000_000)

    def cache_key(self) -> str:
        """Content address of the rendered overlay: the same request reuses the same object, and
        the motion worker derives the key itself, so callers never choose where it writes."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return f"motion/{self.template}/{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}.mov"


class MotionJob(BaseModel):
    """Celery message for ``studio.motion.render``; the result goes to ``result_key``."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    request: MotionRequest


HEARTBEAT_KEY = "studio:motion:heartbeat"
HEARTBEAT_TTL_SECONDS = 30
RESULT_TTL_SECONDS = 600
TEMPLATES = ("lower-third-v1",)


def result_key(request_id) -> str:
    return f"studio:motion:result:{UUID(str(request_id))}"
