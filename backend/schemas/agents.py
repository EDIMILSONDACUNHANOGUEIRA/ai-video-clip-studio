"""Bounded references to editorial tools and content-free review records."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import EditDecisionList, StrictModel
from backend.schemas.understanding import VideoUnderstanding

ToolName = Literal[
    "caption",
    "caption_emphasis",
    "zoom",
    "pause_removal",
    "transition",
    "sound_effect",
    "creative_preset",
    "visual_asset",
]


class ToolCall(StrictModel):
    tool: ToolName
    decision: int = Field(ge=0, le=255)


class DirectedEdit(StrictModel):
    plan: EditDecisionList
    calls: list[ToolCall] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def complete_calls(self):
        if len(self.calls) != len(self.plan.timeline) or any(
            call.decision != index or call.tool != self.plan.timeline[index].action.type
            for index, call in enumerate(self.calls)
        ):
            raise ValueError("Tools must match every ordered decision exactly")
        return self


class EditingPlan(DirectedEdit):
    """Versioned direction plus measured evidence, compatible with the existing EDL."""

    version: Literal["professional-editing-plan-v1"] = "professional-editing-plan-v1"
    understanding: VideoUnderstanding

    @model_validator(mode="after")
    def same_source(self):
        if any(
            getattr(self.plan, key) != getattr(self.understanding, key)
            for key in ("video_id", "start_us", "end_us")
        ):
            raise ValueError("Understanding must match the planned source")
        return self


class AgentReview(StrictModel):
    version: Literal["editor-review-v1"] = "editor-review-v1"
    stage: Literal["compilation", "render"]
    status: Literal["approved"] = "approved"
    checks: list[str] = Field(min_length=1, max_length=16)
