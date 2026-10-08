"""Explicit category packages, with bounded manual overrides."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.editing import CaptionStyle, Intensity
from backend.schemas.fonts import CaptionFont
from backend.schemas.output import OutputFormat

PackageCategory = Literal["podcast", "gameplay", "educational", "storytelling", "motivational", "product", "vlog", "interview", "technology", "tutorial", "news"]


class PackageOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    caption_style: CaptionStyle | None = None
    font_family: CaptionFont | None = None
    output_format: OutputFormat | None = None
    crop_mode: Literal["auto", "center", "fit", "fit_blur", "split"] | None = None
    duration_preset: Literal["15_30", "30_60", "60_90", "auto"] | None = None
    intensity: Intensity | None = None
    zoom: bool | None = None
    music: bool | None = None
    font_size: int | None = Field(default=None, ge=28, le=100)
    max_words: int | None = Field(default=None, ge=1, le=12)


class CategoryPackage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: PackageCategory
    overrides: PackageOverrides = Field(default_factory=PackageOverrides)
