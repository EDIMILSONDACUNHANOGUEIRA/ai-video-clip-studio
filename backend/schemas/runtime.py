"""Public runtime diagnostics deliberately exclude URLs, secrets and media content."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from backend.schemas.editing import StrictModel

DirectorProvider = Literal["deterministic", "ollama", "openai_compatible"]


class DirectorConfiguration(StrictModel):
    provider: DirectorProvider
    model: str | None = Field(default=None, max_length=128)
    configuration_status: Literal[
        "disabled",
        "rules_only",
        "model_missing",
        "configured",
        "external_blocked",
        "configuration_invalid",
        "model_invalid",
        "cloud_disabled",
    ]
    # Configured to attempt inference, not a claim about availability or installation.
    inference_enabled: bool
    service_status: Literal["not_checked"] = "not_checked"
    service_check_scope: Literal["worker"] = "worker"
    fallback_mode: Literal["deterministic_rules"] = "deterministic_rules"


class DirectorObservation(StrictModel):
    provider: DirectorProvider
    model: str | None = Field(default=None, max_length=128)
    llm_status: Literal["disabled", "applied", "fallback"]
    visual_mode: Literal["text_features", "selected_frames"]
    warnings: list[str] = Field(default_factory=list, max_length=24)


class CompletedDirectorObservation(DirectorObservation):
    observed_at: datetime
    source: Literal["last_completed_edit"] = "last_completed_edit"


class DirectorRuntime(StrictModel):
    version: Literal["director-runtime-v1"] = "director-runtime-v1"
    editor_enabled: bool
    verification_scope: Literal["configuration_and_completed_worker_evidence"] = (
        "configuration_and_completed_worker_evidence"
    )
    director: DirectorConfiguration
    last_observation_status: Literal["none", "available", "unavailable"] = "none"
    last_completed_edit: CompletedDirectorObservation | None = None
