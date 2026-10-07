"""The deliberately small timeline exchange contract; canonical microseconds."""
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel


class TimelineSpan(StrictModel):
    source_start_us: int = Field(ge=0, le=14_400_000_000)
    source_end_us: int = Field(gt=0, le=14_400_000_000)
    output_start_us: int = Field(ge=0, le=120_000_000)
    output_end_us: int = Field(gt=0, le=120_000_000)

    @model_validator(mode="after")
    def equal_duration(self):
        if not (self.source_end_us > self.source_start_us and self.output_end_us > self.output_start_us):
            raise ValueError("TIMELINE_INTERVAL_INVALID")
        if self.source_end_us - self.source_start_us != self.output_end_us - self.output_start_us:
            raise ValueError("TIMELINE_SPEED_CHANGE_UNSUPPORTED")
        return self


class CanonicalTimeline(StrictModel):
    version: Literal["studio-timeline-v1"] = "studio-timeline-v1"
    video_id: UUID
    clip_id: UUID
    revision: int = Field(ge=1, le=1_000_000)
    source_duration_us: int = Field(gt=0, le=14_400_000_000)
    fps_numerator: int = Field(default=30, ge=1, le=120_000)
    fps_denominator: int = Field(default=1, ge=1, le=1001)
    output_duration_us: int = Field(gt=0, le=120_000_000)
    spans: list[TimelineSpan] = Field(min_length=1, max_length=64)
    warnings: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def continuous(self):
        if not 1 <= self.fps_numerator / self.fps_denominator <= 120:
            raise ValueError("TIMELINE_FRAME_RATE_INVALID")
        source_end, output_end = 0, 0
        for item in self.spans:
            if item.source_start_us < source_end or item.source_end_us > self.source_duration_us:
                raise ValueError("TIMELINE_SOURCE_INVALID")
            if item.output_start_us != output_end:
                raise ValueError("TIMELINE_OUTPUT_GAP_UNSUPPORTED")
            source_end, output_end = item.source_end_us, item.output_end_us
        if output_end != self.output_duration_us:
            raise ValueError("TIMELINE_DURATION_MISMATCH")
        return self


class TimelineValidateRequest(StrictModel):
    otio_json: str = Field(min_length=1, max_length=2_000_000)


class TimelineValidationResult(StrictModel):
    valid: Literal[True] = True
    mutation: Literal[False] = False
    timeline: CanonicalTimeline
    metadata_only_features: list[str] = Field(default_factory=list, max_length=8)
