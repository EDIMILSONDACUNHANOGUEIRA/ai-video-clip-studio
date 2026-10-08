"""Project brand kit and owned brand assets; plain data, never paths or markup."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from backend.schemas.editing import StrictModel

HexColor = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
AssetId = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
PlainLabel = Annotated[str, Field(min_length=1, max_length=60)]


def plain(value):
    if value is not None and (
        not value.strip() or any(ord(c) < 32 or c in "{}<>\\" for c in value)
    ):
        raise ValueError("Expected plain text without markup")
    return value.strip() if value is not None else value


class Watermark(StrictModel):
    asset_id: AssetId
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right"] = "top_right"
    opacity: float = Field(default=0.7, ge=0.2, le=1.0)
    scale: float = Field(default=0.14, ge=0.06, le=0.25)


class LowerThird(StrictModel):
    title: PlainLabel
    subtitle: str | None = Field(default=None, max_length=60)
    duration_s: float = Field(default=4.0, ge=2.0, le=6.0)
    # "animated" asks for the HyperFrames version; FFmpeg's static card is the fallback.
    style: Literal["static", "animated"] = "static"

    _plain = field_validator("title", "subtitle")(plain)


class BrandKit(StrictModel):
    version: Literal["brand-kit-v1"] = "brand-kit-v1"
    name: PlainLabel = "Minha marca"
    text_color: HexColor = "#FFFFFF"
    highlight_color: HexColor = "#FFD43B"
    outline_color: HexColor = "#101010"
    accent_color: HexColor = "#7C5CFF"
    caption_preset: Literal["Minimal", "Bold", "Podcast", "Dynamic", "Karaoke", "Clean", "Hormozi", "Neon", "Impacto", "Caixa"] | None = None
    # Only the bundled, license-verified font family can be rendered.
    font: Literal["DejaVu Sans", "DejaVu Sans Bold", "Poppins", "Poppins Black", "Anton", "Bebas Neue"] = "DejaVu Sans"
    logo_asset_id: AssetId | None = None
    watermark: Watermark | None = None
    lower_third: LowerThird | None = None
    intro_asset_id: AssetId | None = None
    outro_asset_id: AssetId | None = None

    _plain = field_validator("name")(plain)

    @model_validator(mode="after")
    def distinct(self):
        if self.intro_asset_id and self.intro_asset_id == self.outro_asset_id:
            raise ValueError("Intro and outro must be different assets")
        return self

    def caption_style(self, style: dict) -> dict:
        """Brand colors/font over an existing caption style; position is untouched."""
        values = {
            **style,
            "primary_color": self.text_color.upper(),
            "highlight_color": self.highlight_color.upper(),
            "outline_color": self.outline_color.upper(),
        }
        if self.caption_preset:
            values["preset"] = self.caption_preset
        if self.font == "DejaVu Sans Bold":
            values["font_family"] = "DejaVu Sans"
            values["bold"] = True
        else:
            values["font_family"] = self.font
        return values
