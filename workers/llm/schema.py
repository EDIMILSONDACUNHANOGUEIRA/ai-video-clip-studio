"""Strict, bounded annotations. Scores are evaluations, not probabilities."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_BATCH_CANDIDATES = 8
MAX_RESPONSE_BYTES = 128 * 1024
MAX_CONTEXT_BYTES = 12 * 1024
MAX_CANDIDATE_BYTES = 4096
MAX_OUTPUT_TOKENS = 1024

ShortText = Annotated[str, Field(min_length=1, max_length=240)]


class CandidateEvaluation(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )

    candidate_id: str = Field(min_length=1, max_length=128)
    hook: float = Field(ge=0, le=1)
    semantic: float = Field(ge=0, le=1)
    coherence: float = Field(ge=0, le=1)
    suggested_hook: str = Field(default="", max_length=160)
    reasons: list[ShortText] = Field(min_length=1, max_length=3)

    @field_validator("candidate_id", "suggested_hook")
    @classmethod
    def printable(cls, value):
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Only plain text is accepted")
        return value.strip()

    @field_validator("reasons")
    @classmethod
    def valid_reasons(cls, values):
        if any(
            not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value)
            for value in values
        ):
            raise ValueError("Only nonempty plain text reasons are accepted")
        return [value.strip() for value in values]


class LLMEvaluation(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )
    evaluations: list[CandidateEvaluation] = Field(min_length=1, max_length=MAX_BATCH_CANDIDATES)
