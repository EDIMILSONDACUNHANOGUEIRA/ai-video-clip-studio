"""Measured, bounded evidence for the local director; absent signals stay absent."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from backend.schemas.editing import CategoryDetection, SourceInterval, StrictModel, Time
from backend.schemas.landmarks import LandmarkSample
from backend.schemas.semantic_visual import SemanticCatalogMatch, SemanticVisualSummary


class FaceBox(StrictModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def bounds(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("Face outside sampled frame")
        return self


class VisualFrame(StrictModel):
    time_us: Time
    reasons: list[Literal["boundary", "scene_start", "scene_middle", "key_moment", "coverage"]] = (
        Field(min_length=1, max_length=5)
    )
    brightness: float = Field(ge=0, le=1)
    change_from_previous: float | None = Field(default=None, ge=0, le=1)
    faces: list[FaceBox] = Field(default_factory=list, max_length=20)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    landmarks: LandmarkSample | None = None

    @model_serializer(mode="wrap")
    def compatible_frame(self, handler):
        values = handler(self)
        if self.landmarks is None:
            values.pop("landmarks", None)
        return values

    @model_validator(mode="after")
    def landmark_time(self):
        if self.landmarks and self.landmarks.time_us != self.time_us:
            raise ValueError("Landmarks must refer to the same sampled frame")
        return self


class VisualContext(StrictModel):
    version: Literal["visual-context-v1"] = "visual-context-v1"
    frames: list[VisualFrame] = Field(default_factory=list, max_length=8)
    face_detection_available: bool = False
    warnings: list[str] = Field(default_factory=list, max_length=16)
    semantic: SemanticVisualSummary | None = None

    @model_serializer(mode="wrap")
    def compatible_context(self, handler):
        values = handler(self)
        if self.semantic is None:
            values.pop("semantic", None)
        return values

    @model_validator(mode="after")
    def ordered(self):
        times = [f.time_us for f in self.frames]
        if times != sorted(set(times)):
            raise ValueError("Frames must have distinct ordered canonical timestamps")
        if not self.face_detection_available and any(f.faces for f in self.frames):
            raise ValueError("Faces require a verified detector")
        if self.semantic and any(s.time_us not in times for s in self.semantic.samples):
            raise ValueError("Semantic evidence requires an existing sampled frame")
        return self


class NarrativeMoment(SourceInterval):
    segment_index: int = Field(ge=0, le=4999)
    role: Literal["opening", "key_phrase", "example", "conclusion"]
    reason: str = Field(min_length=1, max_length=200)


class AudioSummary(StrictModel):
    available: bool = False
    mean_rms: float | None = Field(default=None, ge=0, le=1)
    peak_rms: float | None = Field(default=None, ge=0, le=1)
    saturation_fraction: float | None = Field(default=None, ge=0, le=1)
    pauses: list[SourceInterval] = Field(default_factory=list, max_length=128)


class VideoUnderstanding(StrictModel):
    version: Literal["video-understanding-v1"] = "video-understanding-v1"
    video_id: UUID
    start_us: Time
    end_us: Time
    category: CategoryDetection
    topics: list[str] = Field(default_factory=list, max_length=12)
    important_moments: list[NarrativeMoment] = Field(default_factory=list, max_length=24)
    key_phrases: list[str] = Field(default_factory=list, max_length=12)
    scene_changes: list[Time] = Field(default_factory=list, max_length=128)
    audio: AudioSummary = Field(default_factory=AudioSummary)
    visual: VisualContext = Field(default_factory=VisualContext)
    missing_signals: list[
        Literal["visual", "audio", "word_alignment", "speakers", "objects", "emotion", "embeddings"]
    ] = Field(default_factory=list, max_length=7)
    narrative_method: Literal["transcript_heuristic"] = "transcript_heuristic"
    semantic_catalog: list[SemanticCatalogMatch] = Field(default_factory=list, max_length=4)

    @model_serializer(mode="wrap")
    def compatible_understanding(self, handler):
        values = handler(self)
        if not self.semantic_catalog:
            values.pop("semantic_catalog", None)
        return values

    @model_validator(mode="after")
    def bounds(self):
        if not self.start_us < self.end_us:
            raise ValueError("Invalid understanding interval")
        if any(not self.start_us <= f.time_us < self.end_us for f in self.visual.frames):
            raise ValueError("Visual frame outside understanding window")
        if any(
            not self.start_us <= p.start_us < p.end_us <= self.end_us
            for p in [*self.important_moments, *self.audio.pauses]
        ):
            raise ValueError("Evidence outside understanding window")
        if any(not self.start_us < t < self.end_us for t in self.scene_changes):
            raise ValueError("Scene change outside window")
        return self
