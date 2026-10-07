"""Bounded corrections cannot rewrite speech, source intervals or scripts."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel

MAX_REVIEW_ITERATIONS = 2
CorrectionAction = Literal["lower_background_audio", "use_fit_crop", "remove_creative_effects"]


class ReviewIssue(StrictModel):
    code: str = Field(max_length=64)
    severity: Literal["warning", "correctable"]
    action: CorrectionAction | None = None

    @model_validator(mode="after")
    def correction(self):
        if (self.severity == "correctable") != (self.action is not None):
            raise ValueError("Only measured correctable issues may request an action")
        return self


class MediaReview(StrictModel):
    version: Literal["measured-review-v1"] = "measured-review-v1"
    status: Literal["approved", "approved_with_warnings", "needs_correction"]
    issues: list[ReviewIssue] = Field(default_factory=list, max_length=16)
    measured: dict = Field(default_factory=dict)
    unavailable_checks: list[str] = Field(
        default_factory=lambda: [
            "semantic_caption_sync",
            "object_occlusion",
            "human_aesthetic_judgement",
            "background_voice_separation",
            "speaker_identity",
            "semantic_broll_relevance",
        ],
        max_length=16,
    )

    @model_validator(mode="after")
    def status_matches(self):
        expected = (
            "needs_correction"
            if any(i.action for i in self.issues)
            else "approved_with_warnings"
            if self.issues
            else "approved"
        )
        if expected != self.status:
            raise ValueError("Review status must match measured issues")
        return self


class CorrectionPlan(StrictModel):
    version: Literal["correction-plan-v1"] = "correction-plan-v1"
    iteration: int = Field(ge=1, le=MAX_REVIEW_ITERATIONS)
    actions: list[CorrectionAction] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("Repeated correction")
        return self
