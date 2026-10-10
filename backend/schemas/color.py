"""Bounded, display-referred Rec.709 color requests; no file/config/command input."""
from typing import Annotated, Literal

from pydantic import Field

from backend.schemas.editing import StrictModel

ColorPreset = Literal[
    "neutral", "warm", "cool", "cinematic",
    "clean", "natural", "cinematic_soft", "cold", "product", "podcast", "vlog",
    "vibrant", "vintage",
]
RGBPixel = Annotated[list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=3, max_length=3)]


class ColorProfile(StrictModel):
    version: Literal["studio-color-v1"] = "studio-color-v1"
    input_space: Literal["rec709_display"] = "rec709_display"
    output_space: Literal["rec709_display"] = "rec709_display"
    preset: ColorPreset = "neutral"
    exposure_stops: float = Field(default=0.0, ge=-1.0, le=1.0)
    saturation: float = Field(default=1.0, ge=0.5, le=1.5)


class ColorPreviewRequest(StrictModel):
    profile: ColorProfile = Field(default_factory=ColorProfile)
    pixels: list[RGBPixel] = Field(min_length=1, max_length=64)


class ColorCubeRequest(StrictModel):
    profile: ColorProfile = Field(default_factory=ColorProfile)


class ColorPreviewResult(StrictModel):
    provider: Literal["opencolorio"] = "opencolorio"
    provider_version: str
    profile: ColorProfile
    pixels: list[tuple[float, float, float]] = Field(min_length=1, max_length=64)
    lut_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    warnings: list[str] = Field(default_factory=list, max_length=8)
