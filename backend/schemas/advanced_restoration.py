"""Optional x4 restoration provenance; no claim of recovered factual detail."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel


class RestorationReport(StrictModel):
    version: Literal["realesrgan-frame-v1"] = "realesrgan-frame-v1"
    applied: bool = False
    provider: Literal["realesrgan_cpu", "realesrgan_cuda", "disabled", "unavailable"] = "unavailable"
    reason: str = Field(pattern=r"^[a-z0-9_]+$", min_length=1, max_length=80)
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    input_width: int = Field(ge=16, le=256)
    input_height: int = Field(ge=16, le=256)
    output_width: int | None = Field(default=None, ge=64, le=1024)
    output_height: int | None = Field(default=None, ge=64, le=1024)
    scale: Literal[4] = 4
    warnings: list[str] = Field(default_factory=list, max_length=16)
    factual_detail_recovery_verified: Literal[False] = False
    temporal_consistency_verified: Literal[False] = False

    @model_validator(mode="after")
    def provenance(self):
        if self.applied:
            if self.provider not in {"realesrgan_cpu", "realesrgan_cuda"} or self.reason != "applied" or not self.output_sha256 or not self.model_sha256 or self.output_width != self.input_width * 4 or self.output_height != self.input_height * 4:
                raise ValueError("Restoration requires verified x4 output")
        elif self.output_sha256 is not None or self.output_width is not None or self.output_height is not None or self.provider in {"realesrgan_cpu", "realesrgan_cuda"} or self.reason == "applied":
            raise ValueError("Fallback cannot advertise enhanced output")
        return self
