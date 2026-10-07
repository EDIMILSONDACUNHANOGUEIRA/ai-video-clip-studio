"""Fixed creative presets; source/output time and numeric limits are explicit."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import SourceInterval, StrictModel

EffectName = Literal["blur", "vignette", "grain", "color_grade", "chromatic_aberration", "callout"]


class CalloutRegion(StrictModel):
    """Manual normalized box; keep margins and the lower caption area clear."""

    x: float = Field(ge=0.02, le=0.94)
    y: float = Field(ge=0.02, le=0.72)
    width: float = Field(ge=0.04, le=0.8)
    height: float = Field(ge=0.04, le=0.8)

    @model_validator(mode="after")
    def inside_safe_area(self):
        if self.x + self.width > 0.98 or self.y + self.height > 0.76:
            raise ValueError("Callout must stay inside margins and above the caption area")
        return self


class CreativeEffect(SourceInterval):
    name: EffectName
    strength: float = Field(default=0.25, ge=0.05, le=0.5)
    region: CalloutRegion | None = None
    reason: str = Field(
        default="Efeito selecionado manualmente para revisão.", min_length=1, max_length=200
    )

    @model_validator(mode="after")
    def duration(self):
        if self.end_us - self.start_us > 4_000_000:
            raise ValueError("Creative effect exceeds four seconds")
        if (self.name == "callout") != (self.region is not None):
            raise ValueError("Only callout requires a region")
        return self


class CreativeTimeline(StrictModel):
    version: Literal["creative-effects-v1"] = "creative-effects-v1"
    duration_us: int = Field(gt=0, le=120_000_000)
    items: list[CreativeEffect] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def budget(self):
        previous, total = -1, 0
        for item in self.items:
            if item.start_us < previous or item.end_us > self.duration_us:
                raise ValueError("Effects must be disjoint and inside output")
            total += item.end_us - item.start_us
            previous = item.end_us
        if total > self.duration_us // 4:
            raise ValueError("Creative effects exceed quarter of output")
        return self
