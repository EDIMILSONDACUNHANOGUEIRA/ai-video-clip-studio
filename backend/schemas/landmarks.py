"""Bounded sampled subject geometry, without identity or biometric embeddings."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel, Time

ModelDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class LandmarkRegion(StrictModel):
    kind: Literal["face", "head", "body"]
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def internal(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("Subject region lies outside sampled frame")
        return self


class LandmarkSample(StrictModel):
    version: Literal["visual-landmarks-v1"] = "visual-landmarks-v1"
    time_us: Time
    provider: Literal["mediapipe_tasks", "haar_fallback", "unavailable", "disabled"]
    face_available: bool = False
    body_available: bool = False
    boxes: list[LandmarkRegion] = Field(default_factory=list, max_length=20)
    model_hashes: dict[Literal["face", "pose"], ModelDigest] = Field(default_factory=dict)
    warnings: list[Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{1,80}$")]] = Field(
        default_factory=list, max_length=16
    )

    @model_validator(mode="after")
    def provenance(self):
        faces = any(region.kind in {"face", "head"} for region in self.boxes)
        bodies = any(region.kind == "body" for region in self.boxes)
        if faces and not self.face_available or bodies and not self.body_available:
            raise ValueError("Subject boxes require an available detector")
        if self.provider == "mediapipe_tasks":
            if self.face_available != ("face" in self.model_hashes):
                raise ValueError("Face detector requires a verified model digest")
            if self.body_available != ("pose" in self.model_hashes):
                raise ValueError("Body detector requires a verified model digest")
        elif self.model_hashes or self.body_available:
            raise ValueError("Fallback cannot claim MediaPipe body evidence")
        if self.provider in {"unavailable", "disabled"} and (self.boxes or self.face_available):
            raise ValueError("Unavailable subject evidence cannot contain observations")
        if len(set(self.warnings)) != len(self.warnings):
            raise ValueError("Duplicate subject warnings")
        return self


class LandmarkBatch(StrictModel):
    samples: list[LandmarkSample] = Field(max_length=8)

    @model_validator(mode="after")
    def ordered(self):
        times = [sample.time_us for sample in self.samples]
        if times != sorted(set(times)):
            raise ValueError("Subject samples require ordered distinct timestamps")
        return self
