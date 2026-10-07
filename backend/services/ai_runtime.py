"""Pure, bounded summaries; diagnostic reads never connect to an LLM service."""

from pydantic import ValidationError

from backend.schemas.runtime import DirectorConfiguration, DirectorObservation
from workers.llm.providers import LLMError, _model_name, normalize_local_url

DIRECTOR_WARNINGS = frozenset(
    {
        "LLM_CLOUD_DISABLED",
        "LLM_CONFIGURATION_INVALID",
        "LLM_CONTEXT_INVALID",
        "LLM_CONTEXT_LIMIT",
        "LLM_EXTERNAL_DISABLED",
        "LLM_IMAGES_INVALID",
        "LLM_LOCAL_MODEL_UNVERIFIED",
        "LLM_MODEL_INVALID",
        "LLM_REDIRECT_BLOCKED",
        "LLM_RESPONSE_INCOMPLETE",
        "LLM_RESPONSE_INVALID",
        "LLM_RESPONSE_LIMIT",
        "LLM_SERVICE_UNAVAILABLE",
        "LLM_STRUCTURED_OUTPUT_UNSUPPORTED",
        "LLM_SYNC_CONTEXT_REQUIRED",
        "LLM_TIMEOUT",
        "LLM_TIMEOUT_INVALID",
        "LLM_URL_INVALID",
    }
)


def safe_model_name(value):
    try:
        _model_name(value)
    except LLMError:
        return None
    return value


def director_configuration(settings) -> DirectorConfiguration:
    """Match Director selection without constructing a client or probing API loopback."""
    provider, model, status = "deterministic", None, "rules_only"
    if not settings.ai_editor_enabled:
        status = "disabled"
    elif settings.director_ollama_enabled or settings.llm_provider == "ollama":
        provider = "ollama"
        model = (
            settings.director_ollama_model
            if settings.director_ollama_enabled
            else settings.llm_model
        )
        endpoint = settings.ollama_url
    elif settings.llm_provider == "openai_compatible":
        provider, model, endpoint = "openai_compatible", settings.llm_model, settings.llm_base_url
    if provider != "deterministic":
        try:
            local = normalize_local_url(endpoint, compatible=provider == "openai_compatible")
            status = "configured" if local else "external_blocked"
        except LLMError:
            status = "configuration_invalid"
        if status == "configured":
            if model == "":
                status = "model_missing"
            else:
                try:
                    _model_name(model)
                except LLMError as exc:
                    status = (
                        "cloud_disabled" if exc.code == "LLM_CLOUD_DISABLED" else "model_invalid"
                    )
        model = safe_model_name(model)
    return DirectorConfiguration(
        provider=provider,
        model=model,
        configuration_status=status,
        inference_enabled=status == "configured",
    )


def director_observation(report) -> dict | None:
    """Allowlisted evidence persisted with a successfully published AI plan."""
    if not isinstance(report, dict):
        return None
    runtime = report.get("director_runtime")
    if not isinstance(runtime, dict):
        return None
    proposal = report.get("proposal")
    warnings = proposal.get("warnings", []) if isinstance(proposal, dict) else []
    warnings = (
        sorted(
            {
                warning
                for warning in warnings[:24]
                if isinstance(warning, str) and warning in DIRECTOR_WARNINGS
            }
        )
        if isinstance(warnings, list)
        else []
    )
    try:
        observation = DirectorObservation(
            provider=runtime.get("provider"),
            model=safe_model_name(runtime.get("model")),
            llm_status=runtime.get("llm_status"),
            visual_mode=runtime.get("visual_mode"),
            warnings=warnings,
        )
        if observation.llm_status == "applied" and (
            observation.provider == "deterministic" or observation.model is None
        ):
            return None
        if observation.provider == "deterministic":
            observation = observation.model_copy(update={"model": None})
        return observation.model_dump(mode="json")
    except ValidationError:
        return None
