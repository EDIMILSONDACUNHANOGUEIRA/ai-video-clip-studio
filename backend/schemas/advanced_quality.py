"""Public, bounded measured quality reports; no private paths or caption text."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel

QualityStatus = Literal["PASS", "WARNING", "FAIL"]


class QualityCheck(StrictModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    status: QualityStatus
    message: str = Field(min_length=1, max_length=300)


class QualityMeasurements(StrictModel):
    duration_us: int | None = Field(default=None, ge=1, le=14_400_000_000)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    sampled_frames: int = Field(default=0, ge=0, le=8)
    near_black_samples: int = Field(default=0, ge=0, le=8)
    mean_luma: float | None = Field(default=None, ge=0, le=1)
    near_black_pixel_fraction: float | None = Field(default=None, ge=0, le=1)
    sampled_audio_windows: int = Field(default=0, ge=0, le=3)
    pcm_sample_count: int = Field(default=0, ge=0, le=192000)
    sample_peak: float | None = Field(default=None, ge=0, le=1)
    saturated_sample_fraction: float | None = Field(default=None, ge=0, le=1)
    caption_cues: int = Field(default=0, ge=0, le=5000)
    fast_caption_cues: int = Field(default=0, ge=0, le=5000)
    short_caption_cues: int = Field(default=0, ge=0, le=5000)
    out_of_bounds_caption_cues: int = Field(default=0, ge=0, le=5000)
    maximum_caption_characters_per_second: float | None = Field(default=None, ge=0, le=2e9)
    frozen_samples: int = Field(default=0, ge=0, le=8)
    duplicate_frame_fraction: float | None = Field(default=None, ge=0, le=1)
    approximate_loudness_lufs: float | None = Field(default=None, ge=-120, le=10)
    overlapping_caption_cues: int = Field(default=0, ge=0, le=5000)


class ProfessionalQualityReport(StrictModel):
    version: Literal["professional-quality-v1"] = "professional-quality-v1"
    status: QualityStatus
    decoded: bool = False
    inspected_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    checks: list[QualityCheck] = Field(max_length=24)
    measurements: QualityMeasurements = Field(default_factory=QualityMeasurements)
    recommendations: list[str] = Field(default_factory=list, max_length=12)
    unavailable_checks: list[str] = Field(
        default_factory=lambda: [
            "continuous_black_frame_detection",
            "true_peak_and_loudness_lufs",
            "caption_glyph_pixel_bounds",
            "semantic_caption_sync",
            "human_aesthetic_judgement",
        ],
        max_length=16,
    )
    automatic_changes: Literal[False] = False

    @model_validator(mode="after")
    def coherent(self):
        expected = (
            "FAIL"
            if any(c.status == "FAIL" for c in self.checks)
            else "WARNING"
            if any(c.status == "WARNING" for c in self.checks)
            else "PASS"
        )
        if not self.checks or expected != self.status:
            raise ValueError("Quality status must match actual checks")
        if self.measurements.near_black_samples > self.measurements.sampled_frames:
            raise ValueError("Black samples cannot exceed actual samples")
        return self


class ThumbnailCandidate(StrictModel):
    candidate_index: int = Field(ge=0, le=7)
    output_time_us: int = Field(ge=0, le=14_400_000_000)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mime_type: Literal["image/jpeg"] = "image/jpeg"
    score: float = Field(ge=0, le=1)
    mean_luma: float = Field(ge=0, le=1)
    contrast: float = Field(ge=0, le=1)
    edge_difference: float = Field(ge=0, le=1)
    near_black_pixel_fraction: float = Field(ge=0, le=1)
    selected: bool


class ThumbnailReport(StrictModel):
    version: Literal["real-frame-thumbnails-v1"] = "real-frame-thumbnails-v1"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    candidates: list[ThumbnailCandidate] = Field(max_length=8)
    selected_candidate_indices: list[int] = Field(max_length=4)
    warnings: list[str] = Field(default_factory=list, max_length=8)
    method: Literal["sampled_exposure_contrast_edges_v1"] = "sampled_exposure_contrast_edges_v1"
    generated_content: Literal[False] = False
    aesthetic_quality_assessed: Literal[False] = False

    @model_validator(mode="after")
    def selected_consistent(self):
        indices = [c.candidate_index for c in self.candidates]
        if len(set(indices)) != len(indices):
            raise ValueError("Repeated thumbnail candidate")
        selected = self.selected_candidate_indices
        if len(set(selected)) != len(selected) or set(selected) != {
            c.candidate_index for c in self.candidates if c.selected
        }:
            raise ValueError("Selected thumbnails must be actual candidates")
        return self
