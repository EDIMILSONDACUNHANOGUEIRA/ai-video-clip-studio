"""Typed GPU offload requests. They carry sample data and the expected model hash only: the GPU
worker builds the child-process input from its own verified model mounts, never from paths,
commands or file names sent by the caller."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.advanced_visual import SubjectROI

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def Base64(max_bytes: int):  # noqa: N802 - type factory
    # Base64 grows 4/3; the decoded size is checked again by the child process.
    return Annotated[str, Field(min_length=4, max_length=(max_bytes + 2) // 3 * 4,
                                pattern=r"^[A-Za-z0-9+/]+={0,2}$")]


class SegmentationOffload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["segmentation"] = "segmentation"
    jpeg: Base64(180_000)
    region: SubjectROI
    time_us: int = Field(ge=0, le=14_400_000_000)
    model_sha256: Sha256


class EmbeddingOffload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["embedding"] = "embedding"
    model: Literal["ViT-B-32"] = "ViT-B-32"
    model_sha256: Sha256
    images: list[Base64(180_000)] = Field(default_factory=list, max_length=40)
    texts: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=12)


class RestorationOffload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    operation: Literal["restoration"] = "restoration"
    source_png: Base64(512 * 1024)
    source_sha256: Sha256
    model_sha256: Sha256


GpuRequest = Annotated[SegmentationOffload | EmbeddingOffload | RestorationOffload,
                       Field(discriminator="operation")]
OPERATIONS = ("segmentation", "embedding", "restoration")


class GpuJob(BaseModel):
    """Celery message for ``studio.gpu.run``; the child output goes to ``result_key``."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    request: GpuRequest


HEARTBEAT_KEY = "studio:gpu:heartbeat"
HEARTBEAT_TTL_SECONDS = 30
RESULT_TTL_SECONDS = 300
# Largest child output (SAM2 mask + overlay as base64 JSON, or a restored 1024 px PNG).
MAX_RESULT_BYTES = 6 * 1024 * 1024


def result_key(request_id) -> str:
    return f"studio:gpu:result:{UUID(str(request_id))}"
