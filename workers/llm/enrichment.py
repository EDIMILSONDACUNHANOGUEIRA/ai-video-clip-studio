"""Optional, atomic semantic scoring with complete deterministic fallback."""

import copy
import json
import math
import re
import time
from types import MappingProxyType

from workers.llm.providers import LLMError, LLMProvider
from workers.llm.schema import (
    MAX_BATCH_CANDIDATES,
    MAX_CANDIDATE_BYTES,
    MAX_CONTEXT_BYTES,
    LLMEvaluation,
)

LLM_WEIGHTS = MappingProxyType(
    {
        "hook": 0.20,
        "speech": 0.15,
        "audio": 0.10,
        "visual": 0.10,
        "semantic": 0.20,
        "standalone": 0.25,
    }
)
VERSION = "local-llm-clip-score-v1"


def _batches(candidates):
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 384:
        raise LLMError("LLM_CANDIDATES_INVALID")
    batches, current, identifiers = [], [], set()
    for ordinal, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            raise LLMError("LLM_CANDIDATES_INVALID")
        identifier = candidate.get("candidate_id", candidate.get("id"))
        identifier = str(identifier) if identifier is not None else f"candidate-{ordinal:04d}"
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", identifier)
            or identifier in identifiers
        ):
            raise LLMError("LLM_CANDIDATE_IDS_INVALID")
        identifiers.add(identifier)
        text = candidate.get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.encode("utf-8")) > MAX_CANDIDATE_BYTES
        ):
            raise LLMError("LLM_CONTEXT_LIMIT")
        start, end = candidate.get("start_us"), candidate.get("end_us")
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise LLMError("LLM_CANDIDATES_INVALID")
        item = {"candidate_id": identifier, "start_us": start, "end_us": end, "text": text}
        proposed = current + [item]
        if current and (
            len(proposed) > MAX_BATCH_CANDIDATES
            or len(json.dumps({"candidates": proposed}, ensure_ascii=False).encode("utf-8"))
            > MAX_CONTEXT_BYTES
        ):
            batches.append(current)
            current = [item]
        else:
            current = proposed
    if current:
        batches.append(current)
    return batches


def _deterministic_weight(metrics) -> float:
    if not isinstance(metrics, dict) or set(metrics) != set(LLM_WEIGHTS):
        raise LLMError("LLM_BASE_METRICS_INVALID")
    for value in metrics.values():
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value <= 1
        ):
            raise LLMError("LLM_BASE_METRICS_INVALID")
    deterministic = sum(
        weight
        for key, weight in LLM_WEIGHTS.items()
        if key != "semantic" and metrics[key] is not None
    )
    if deterministic == 0:
        raise LLMError("LLM_NO_DETERMINISTIC_SIGNALS")
    return deterministic


def _score(candidate: dict, evaluation, *, model: str, provider_name: str):
    metrics = dict(candidate["metrics"])
    deterministic = _deterministic_weight(metrics)
    baseline = {
        key: copy.deepcopy(candidate.get(key))
        for key in ("score", "coverage", "metrics", "weights", "version", "reasons")
    }
    metrics["semantic"] = evaluation.semantic
    effective = {
        key: 0.20
        if key == "semantic"
        else weight * 0.80 / deterministic
        if metrics[key] is not None
        else 0.0
        for key, weight in LLM_WEIGHTS.items()
    }
    score = round(
        100 * sum(effective[key] * value for key, value in metrics.items() if value is not None)
    )
    original_reasons = candidate.get("reasons", [])
    if not isinstance(original_reasons, list) or any(
        not isinstance(reason, str) for reason in original_reasons
    ):
        raise LLMError("LLM_BASE_METRICS_INVALID")
    return {
        **candidate,
        "metrics": metrics,
        "weights": dict(LLM_WEIGHTS),
        "score": score,
        "effective_weights": effective,
        "coverage": round(deterministic + 0.20, 6),
        "version": VERSION,
        "reasons": original_reasons
        + ["Fase 7: avaliação subjetiva por IA local; não estima viralização."]
        + [f"IA local: {reason}" for reason in evaluation.reasons],
        "llm": {
            "candidate_id": evaluation.candidate_id,
            "provider": provider_name,
            "model": model,
            "suggested_hook": evaluation.suggested_hook,
            "semantic": evaluation.semantic,
            "hook": evaluation.hook,
            "coherence": evaluation.coherence,
            "reasons": evaluation.reasons,
            "missing_metrics": [key for key, value in metrics.items() if value is None],
            "baseline": baseline,
            "is_ai_evaluation": True,
            "confidence_calibrated": False,
        },
    }


def enrich_analysis(
    analysis: dict, *, provider: LLMProvider | None, model: str, timeout_seconds=15
) -> dict:
    if not isinstance(analysis, dict):
        raise LLMError("LLM_ANALYSIS_INVALID")
    original = copy.deepcopy(analysis)

    def fallback(code, status="FALLBACK"):
        result = copy.deepcopy(original)
        result["llm"] = {
            "status": status,
            "code": code,
            "applied": False,
            "selection_recomputed": False,
        }
        return result

    if provider is None:
        return fallback("LLM_DISABLED", "DISABLED")
    if getattr(provider, "is_local", False) is not True:
        return fallback("LLM_EXTERNAL_DISABLED")
    try:
        if (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 60
        ):
            raise LLMError("LLM_TIMEOUT_INVALID")
        deadline = time.monotonic() + timeout_seconds
        batches = _batches(original.get("candidates"))
        for candidate in original["candidates"]:
            _deterministic_weight(candidate.get("metrics"))
        validated, identifiers = {}, []
        for batch in batches:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LLMError("LLM_TIMEOUT")
            response = provider.evaluate(
                {"candidates": batch}, model=model, timeout_seconds=remaining
            )
            if time.monotonic() >= deadline:
                raise LLMError("LLM_TIMEOUT")
            response = LLMEvaluation.model_validate(
                response.model_dump() if isinstance(response, LLMEvaluation) else response
            )
            expected = {item["candidate_id"] for item in batch}
            returned = [item.candidate_id for item in response.evaluations]
            if (
                len(returned) != len(expected)
                or len(set(returned)) != len(returned)
                or set(returned) != expected
            ):
                raise LLMError("LLM_CANDIDATE_IDS_INVALID")
            validated.update({item.candidate_id: item for item in response.evaluations})
            identifiers.extend(item["candidate_id"] for item in batch)
        result = copy.deepcopy(original)
        result["candidates"] = [
            _score(candidate, validated[identifier], model=model, provider_name=provider.name)
            for candidate, identifier in zip(original["candidates"], identifiers, strict=True)
        ]
        result["llm"] = {
            "status": "APPLIED",
            "code": None,
            "applied": True,
            "provider": provider.name,
            "model": model,
            "version": VERSION,
            "selection_recomputed": False,
            "evaluated_candidates": len(identifiers),
            "batch_count": len(batches),
        }
        return result
    except LLMError as exc:
        code = (
            exc.code
            if isinstance(exc.code, str) and re.fullmatch(r"LLM_[A-Z_]{1,50}", exc.code)
            else "LLM_SERVICE_UNAVAILABLE"
        )
        return fallback(code)
    except Exception:
        return fallback("LLM_RESPONSE_INVALID")
