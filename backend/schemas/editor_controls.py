"""Optional per-revision editor controls. Absent block = legacy behavior."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import SourceInterval, StrictModel


class SmartCaptionOptions(StrictModel):
    version: Literal["smart-captions-v1"] = "smart-captions-v1"
    max_lines: int = Field(default=2, ge=1, le=2)
    punctuation_breaks: bool = True
    keyword_emphasis: bool = False
    emoji: bool = False
    speaker_aware: bool = False
    dynamic_position: bool = False


class EditorLocks(StrictModel):
    """Elements the automatic editor must not change in a new revision."""

    scenes: list[SourceInterval] = Field(default_factory=list, max_length=32)
    audio: bool = False
    captions: bool = False
    crop: bool = False
    broll: bool = False

    @model_validator(mode="after")
    def ordered(self):
        previous = -1
        for scene in self.scenes:
            if scene.start_us < previous:
                raise ValueError("Locked scenes must be ordered and disjoint")
            previous = scene.end_us
        return self

    def any(self):
        return bool(self.scenes) or self.audio or self.captions or self.crop or self.broll


class EditorControls(StrictModel):
    version: Literal["editor-controls-v1"] = "editor-controls-v1"
    smart_captions: SmartCaptionOptions | None = None
    locks: EditorLocks | None = None
    brand_kit: bool = False
