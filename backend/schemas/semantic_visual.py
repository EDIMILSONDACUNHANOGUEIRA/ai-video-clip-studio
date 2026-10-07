"""Similarity evidence from local encoders; scores are not object detections."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import ArtifactId, Checksum, StrictModel, Time, VisualTopic


class SemanticMatch(StrictModel):
    topic: VisualTopic
    cosine: float = Field(ge=-1, le=1, allow_inf_nan=False)


class SemanticSample(StrictModel):
    time_us: Time
    matches: list[SemanticMatch] = Field(max_length=2)


class SemanticVisualSummary(StrictModel):
    version: Literal["semantic-visual-v1"] = "semantic-visual-v1"
    available: bool = False
    model: Literal["ViT-B-32"] = "ViT-B-32"
    model_sha256: Checksum | None = None
    samples: list[SemanticSample] = Field(default_factory=list, max_length=8)
    warnings: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def grounded(self):
        times = [item.time_us for item in self.samples]
        if times != sorted(set(times)):
            raise ValueError("Semantic samples must have distinct ordered timestamps")
        if not self.available and self.samples or self.available and not self.model_sha256:
            raise ValueError("Semantic evidence requires verified local model")
        return self


class SemanticCatalogMatch(StrictModel):
    artifact_id: ArtifactId
    cosine: float = Field(ge=-1, le=1, allow_inf_nan=False)
    model: Literal["ViT-B-32"] = "ViT-B-32"
    model_sha256: Checksum
