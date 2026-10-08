from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_serializer, model_validator

from backend.schemas.advanced_editing import AdvancedEditingOptions
from backend.schemas.category_package import CategoryPackage
from backend.schemas.editing import EditingOptions
from backend.schemas.editor_controls import EditorControls
from backend.schemas.fonts import CaptionFont
from backend.schemas.output import OutputFormat


class Platform(StrEnum):
    TIKTOK = "tiktok"
    SHORTS = "youtube_shorts"
    REELS = "instagram_reels"


class DurationPreset(StrEnum):
    SHORT = "15_30"
    MEDIUM = "30_60"
    LONG = "60_90"
    AUTO = "auto"


class Style(StrEnum):
    PODCAST = "podcast"
    EDUCATIONAL = "educational"
    STORYTELLING = "storytelling"
    GAMEPLAY = "gameplay"
    INTERVIEW = "interview"
    DYNAMIC = "dynamic"


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f]+$")]
    platform: Platform = Platform.SHORTS
    duration_preset: DurationPreset = DurationPreset.AUTO
    style: Style = Style.PODCAST


class ProcessingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: UUID
    pipeline: str = Field(
        default="media_preparation", pattern="^(media_preparation|transcription|analysis|clips)$"
    )
    max_clips: int = Field(default=3, ge=1, le=10)
    language: str | None = Field(default=None, pattern="^[a-z]{2,3}$")
    caption_style: str = Field(default="Bold", pattern="^(Minimal|Bold|Podcast|Dynamic|Karaoke|Clean|Hormozi|Neon|Impacto|Caixa)$")
    auto_edit_options: EditingOptions | None = None
    category_package: CategoryPackage | None = None
    clip_producer: bool = Field(default=False, strict=True)
    output_format: OutputFormat | None = None
    crop_mode: str = Field(default="auto", pattern="^(auto|center|fit|fit_blur|split)$")

    @model_validator(mode="after")
    def validate_auto_edit(self):
        if self.category_package is not None and self.pipeline != "clips":
            raise ValueError("Category packages require clip generation")
        if self.clip_producer and self.pipeline not in {"analysis", "clips"}:
            raise ValueError("Clip producer requires analysis or clip generation")
        if self.auto_edit_options is not None and self.pipeline != "clips":
            raise ValueError("Automatic editing requires clip generation")
        return self

    @model_serializer(mode="wrap")
    def legacy_processing(self, handler):
        values = handler(self)
        if self.category_package is None:
            values.pop("category_package", None)
        if not self.clip_producer:
            values.pop("clip_producer", None)
        if self.output_format in (None, "9:16"):
            values.pop("output_format", None)
        if self.crop_mode == "auto":
            values.pop("crop_mode", None)
        return values


class RevisionDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    expected_revision: int = Field(ge=1)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    caption_style: str = Field(default="Bold", pattern="^(Minimal|Bold|Podcast|Dynamic|Karaoke|Clean|Hormozi|Neon|Impacto|Caixa)$")
    font_size: int = Field(default=64, ge=28, le=100)
    font_family: CaptionFont | None = None
    caption_x: float = Field(default=0.5, ge=0.1, le=0.9)
    caption_y: float = Field(default=0.82, ge=0.1, le=0.9)
    max_words: int = Field(default=5, ge=1, le=12)
    crop_mode: str = Field(default="auto", pattern="^(auto|center|fit|fit_blur|split)$")
    output_format: OutputFormat | None = None
    zoom: float = Field(default=1, ge=1, le=2)
    crop_x: float | None = Field(default=None, ge=0, le=1)
    crop_y: float | None = Field(default=None, ge=0, le=1)
    volume: float = Field(default=1, ge=0, le=2)
    captions: list[dict] | None = Field(default=None, max_length=2000)
    music_asset_id: UUID | None = None
    music_volume: float = Field(default=0.15, ge=0, le=1)
    music_offset_us: int = Field(default=0, ge=0, le=599_999_999, strict=True)
    music_ducking: bool = Field(default=True, strict=True)
    remove_silence: bool = Field(default=False, strict=True)
    silence_min_us: int = Field(default=700_000, ge=300_000, le=5_000_000, strict=True)
    silence_padding_us: int = Field(default=150_000, ge=50_000, le=500_000, strict=True)
    advanced: AdvancedEditingOptions | None = None
    editor: EditorControls | None = None

    @model_serializer(mode="wrap")
    def legacy_document(self, handler):
        values = handler(self)
        if self.output_format in (None, "9:16"):
            values.pop("output_format", None)
        if self.font_family is None:
            values.pop("font_family", None)
        for key in ("advanced", "editor"):
            if values.get(key) is None:
                values.pop(key, None)
        return values

    @model_validator(mode="after")
    def validate_interval(self):
        if self.end_us <= self.start_us or self.end_us - self.start_us > 120_000_000:
            raise ValueError("Intervalo inválido")
        locks = self.editor.locks if self.editor else None
        if locks and any(
            s.start_us < self.start_us or s.end_us > self.end_us for s in locks.scenes
        ):
            raise ValueError("Cenas bloqueadas devem estar dentro do trecho")
        if self.captions is not None:
            previous_start = -1
            for item in self.captions:
                if set(item) - {"start_us", "end_us", "text", "timestamp_source"}:
                    raise ValueError("Campos de legenda inválidos")
                if not isinstance(item.get("text"), str) or len(item["text"]) > 500:
                    raise ValueError("Texto de legenda inválido")
                start, end = item.get("start_us"), item.get("end_us")
                if (
                    type(start) is not int
                    or type(end) is not int
                    or start < self.start_us
                    or end > self.end_us
                    or end <= start
                ):
                    raise ValueError("Tempos de legenda inválidos")
                if start < previous_start:
                    raise ValueError("Legendas devem estar em ordem temporal")
                previous_start = start
        return self


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    token: SecretStr = Field(min_length=32, max_length=256)
