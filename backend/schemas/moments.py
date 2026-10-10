"""Opt-in moment editing: canonical evidence and a closed, bounded operation catalog."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Time = Annotated[int, Field(ge=0, le=14_400_000_000)]


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True, frozen=True
    )


class SourceInterval(StrictModel):
    start_us: Time
    end_us: Time

    @model_validator(mode="after")
    def ordered(self):
        if self.end_us <= self.start_us:
            raise ValueError("Expected a positive interval")
        return self


MomentType = Literal[
    "laugh", "shout", "audio_peak", "punchline", "speaker_change", "game_action", "silence"
]
OperationName = Literal[
    "punch_in",
    "shake",
    "flash",
    "speed_ramp",
    "freeze_text",
    "whip",
    "glitch",
    "flash_transition",
    "slow_replay",
    "hook",
    "progress",
    "cta",
    "loop",
    "keyword",
    "reaction",
    "profanity_beep",
    "waveform",
]


class Moment(SourceInterval):
    type: MomentType
    intensity: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    provider: Literal[
        "measured",
        "transcript_heuristic",
        "audio_visual_heuristic",
        "pyannote_local",
        "ollama_local",
    ]
    evidence: list[str] = Field(min_length=1, max_length=6)
    segment_index: int | None = Field(default=None, ge=0, le=49_999)


class MomentAnalysis(StrictModel):
    version: Literal["moment-analysis-v1"] = "moment-analysis-v1"
    duration_us: Time
    scope: Literal["whole_source"] = "whole_source"
    items: list[Moment] = Field(default_factory=list, max_length=4096)
    warnings: list[str] = Field(default_factory=list, max_length=16)
    coverage: dict[str, int] = Field(default_factory=dict)
    scene_boundaries_us: list[Time] = Field(default_factory=list, max_length=2048)

    @model_validator(mode="after")
    def canonical(self):
        if self.duration_us <= 0 or any(item.end_us > self.duration_us for item in self.items):
            raise ValueError("Moment outside source")
        if self.items != sorted(
            self.items, key=lambda item: (item.start_us, item.end_us, item.type)
        ):
            raise ValueError("Moments must be ordered")
        if self.scene_boundaries_us != sorted(set(self.scene_boundaries_us)) or any(
            t >= self.duration_us for t in self.scene_boundaries_us
        ):
            raise ValueError("Scene boundaries must be canonical")
        return self


class MomentEditingOptions(StrictModel):
    """Every new feature is off until the owner explicitly enables its checkbox."""

    punch_in: bool = False
    shake: bool = False
    flash: bool = False
    speed_ramp: bool = False
    freeze_text: bool = False
    transitions: Literal["none", "whip", "glitch", "flash_transition"] = "none"
    slow_replay: bool = False
    interpolate_replay: bool = False
    hook: bool = False
    progress: bool = False
    cta: bool = False
    loop: bool = False
    keywords: bool = False
    reactions: bool = False
    profanity_beep: bool = False
    waveform: bool = False
    category_layout: bool = False
    stacked_people: bool = False
    color: Literal["preserve", "cinema", "vibrant", "vintage"] = "preserve"
    hook_text: str | None = Field(default=None, max_length=80)
    cta_text: str = Field(default="Parte 2 no perfil", min_length=1, max_length=60)

    @field_validator("hook_text", "cta_text")
    @classmethod
    def plain_text(cls, value):
        if value is not None and any(ord(c) < 32 or c in "{}<>\\" for c in value):
            raise ValueError("Only plain overlay text is permitted")
        return value

    @model_validator(mode="after")
    def interpolation_requires_replay(self):
        if self.interpolate_replay and not self.slow_replay:
            raise ValueError("Interpolation requires replay")
        if self.stacked_people and not self.category_layout:
            raise ValueError("Stacked people require category layout")
        return self


class MomentOperation(SourceInterval):
    name: OperationName
    strength: float = Field(default=0.2, ge=0.05, le=0.4)
    text: str | None = Field(default=None, min_length=1, max_length=80)
    reaction: Literal["smile", "surprise", "spark"] | None = None
    evidence: list[str] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def closed_parameters(self):
        text_names = {"hook", "cta", "keyword", "freeze_text"}
        if (self.name in text_names) != (self.text is not None):
            raise ValueError("Only text operations require text")
        if self.text and any(ord(c) < 32 or c in "{}<>\\" for c in self.text):
            raise ValueError("Only plain text is permitted")
        if (self.name == "reaction") != (self.reaction is not None):
            raise ValueError("Only reaction requires an original sticker")
        if (
            self.name not in {"hook", "progress", "waveform"}
            and self.end_us - self.start_us > 4_000_000
        ):
            raise ValueError("Moment effect exceeds four seconds")
        return self


class MomentTimeline(StrictModel):
    version: Literal["moment-timeline-v1"] = "moment-timeline-v1"
    duration_us: int = Field(gt=0, le=120_000_000)
    items: list[MomentOperation] = Field(default_factory=list, max_length=24)
    warnings: list[str] = Field(default_factory=list, max_length=24)
    interpolation_requested: bool = False

    @model_validator(mode="after")
    def budget(self):
        if any(item.end_us > self.duration_us for item in self.items):
            raise ValueError("Operation outside output")
        temporal = sorted(
            (
                item
                for item in self.items
                if item.name in {"slow_replay", "speed_ramp", "freeze_text", "loop"}
            ),
            key=lambda item: item.start_us,
        )
        if any(a.end_us > b.start_us for a, b in zip(temporal, temporal[1:], strict=False)):
            raise ValueError("Temporal operations must not overlap")
        if (
            sum(item.name == "slow_replay" for item in self.items) > 1
            or sum(item.name == "loop" for item in self.items) > 1
        ):
            raise ValueError("Only one replay and one loop are allowed")
        if (
            self.duration_us
            + sum(
                (item.end_us - item.start_us) * 2 for item in temporal if item.name == "slow_replay"
            )
            + sum(item.end_us - item.start_us for item in temporal if item.name == "loop")
            > 120_000_000
        ):
            raise ValueError("Edited output exceeds 120 seconds")
        return self


class ViewportRegion(StrictModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def inside(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("Viewport outside source")
        return self


class MomentLayout(StrictModel):
    mode: Literal["webcam_split", "people_stacked", "face_hold"]
    regions: list[ViewportRegion] = Field(default_factory=list, max_length=2)
    confidence: float = Field(ge=0, le=1)
    provider: Literal["face_rectangle_heuristic", "anonymous_face_samples", "existing_face_hold"]
    hud_protection: Literal["full_frame_contain", "not_applicable"] = "not_applicable"
    warnings: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def count(self):
        required = 1 if self.mode == "webcam_split" else 2 if self.mode == "people_stacked" else 0
        if len(self.regions) != required:
            raise ValueError("Unexpected viewport count")
        return self
