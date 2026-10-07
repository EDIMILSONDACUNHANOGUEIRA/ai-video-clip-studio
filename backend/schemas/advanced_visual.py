"""Anonymous sampled tracking and explicit subject-mask derivatives."""
from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel


class SubjectROI(StrictModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def bounds(self):
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("ROI_OUTSIDE_IMAGE")
        return self


class TrackedRegion(SubjectROI):
    track_id: int = Field(ge=1, le=128)
    score: float | None = Field(default=None, ge=0, le=1)


class TrackingSample(StrictModel):
    time_us: int = Field(ge=0, le=14_400_000_000)
    regions: list[TrackedRegion] = Field(default_factory=list, max_length=8)


class TrackingReport(StrictModel):
    version: Literal["sampled-bytetrack-v1"] = "sampled-bytetrack-v1"
    available: bool
    anonymous: Literal[True] = True
    continuous_tracking: Literal[False] = False
    detector: Literal["sampled_body_or_face"] = "sampled_body_or_face"
    samples: list[TrackingSample] = Field(default_factory=list, max_length=8)
    warnings: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def ordered(self):
        times = [sample.time_us for sample in self.samples]
        if times != sorted(set(times)) or not self.available and self.samples:
            raise ValueError("TRACKING_OBSERVATIONS_INVALID")
        for sample in self.samples:
            ids = [region.track_id for region in sample.regions]
            if len(ids) != len(set(ids)):
                raise ValueError("TRACKING_IDS_DUPLICATED")
        return self


class SegmentationReport(StrictModel):
    version: Literal["sam2-subject-mask-v1"] = "sam2-subject-mask-v1"
    available: bool
    provider: Literal["sam2.1_hiera_tiny"] = "sam2.1_hiera_tiny"
    time_us: int = Field(ge=0, le=14_400_000_000)
    region: SubjectROI
    width: int | None = Field(default=None, ge=1, le=1280)
    height: int | None = Field(default=None, ge=1, le=1280)
    mask_area_ratio: float | None = Field(default=None, ge=0, le=1)
    predicted_iou: float | None = Field(default=None, ge=0, le=1)
    source_sample_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    mask_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    overlay_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    warnings: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def derivatives(self):
        fields = (self.width, self.height, self.mask_area_ratio, self.predicted_iou,
                  self.source_sample_sha256, self.model_sha256, self.mask_sha256,
                  self.overlay_sha256)
        if self.available:
            if any(value is None for value in fields) or not 0 < self.mask_area_ratio < 1:
                raise ValueError("SAM2_DERIVATIVE_EVIDENCE_REQUIRED")
        elif any(value is not None for value in fields):
            raise ValueError("SAM2_UNAVAILABLE_HAS_NO_DERIVATIVES")
        return self
