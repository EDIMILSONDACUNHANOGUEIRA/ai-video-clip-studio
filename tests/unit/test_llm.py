import copy
import math
import time
from uuid import uuid4

import pytest

from workers.llm import (
    LLM_WEIGHTS,
    LLMError,
    LLMEvaluation,
    LLMProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    enrich_analysis,
)
from workers.llm.providers import normalize_local_url


def analysis_fixture(count=2, *, missing=False):
    candidates = []
    for index in range(count):
        metrics = {
            key: None if key == "semantic" or (missing and key in {"audio", "visual"}) else 0.5
            for key in LLM_WEIGHTS
        }
        candidates.append(
            {
                "id": str(uuid4()),
                "start_us": index * 20_000_000,
                "end_us": (index + 1) * 20_000_000,
                "text": "Texto inteiramente fictício para testar a avaliação local de um candidato.",
                "metrics": metrics,
                "weights": {
                    "hook": 0.2,
                    "speech": 0.2,
                    "audio": 0.15,
                    "visual": 0.15,
                    "semantic": 0.0,
                    "standalone": 0.3,
                },
                "score": 50,
                "coverage": 0.7 if missing else 1.0,
                "version": "deterministic-clip-score-v1",
                "reasons": ["Razão determinística original."],
                "selected": index == 0,
                "selection_rank": 1 if index == 0 else None,
            }
        )
    return {"schema_version": 1, "candidates": candidates, "scenes": [], "outcome": "selected"}


class FixtureProvider(LLMProvider):
    name, is_local = "fixture", True

    def __init__(self, modifier=None):
        self.calls = 0
        self.modifier = modifier

    def evaluate(self, request, *, model, timeout_seconds=15):
        self.calls += 1
        response = {
            "evaluations": [
                {
                    "candidate_id": candidate["candidate_id"],
                    "hook": 1.0,
                    "semantic": 1.0,
                    "coherence": 0.0,
                    "suggested_hook": "Pergunta fictícia?",
                    "reasons": ["Julgamento fictício de teste."],
                }
                for candidate in request["candidates"]
            ]
        }
        return self.modifier(response, self.calls) if self.modifier else response


def test_valid_llm_changes_only_semantic_and_preserves_deterministic_evidence():
    before = analysis_fixture()
    preserved = copy.deepcopy(before)
    after = enrich_analysis(before, provider=FixtureProvider(), model="fixture-local")
    assert before == preserved
    assert after["llm"]["status"] == "APPLIED"
    assert after["llm"]["selection_recomputed"] is False
    assert math.isclose(sum(LLM_WEIGHTS.values()), 1.0)
    for original, enriched in zip(before["candidates"], after["candidates"], strict=True):
        assert original["score"] == 50 and enriched["score"] == 60
        for key in {"hook", "speech", "audio", "visual", "standalone"}:
            assert enriched["metrics"][key] == original["metrics"][key]
        assert enriched["metrics"]["semantic"] == 1.0
        assert enriched["weights"] == dict(LLM_WEIGHTS)
        assert enriched["selected"] == original["selected"]
        assert enriched["selection_rank"] == original["selection_rank"]
        assert enriched["reasons"][: len(original["reasons"])] == original["reasons"]
        assert enriched["llm"]["baseline"]["score"] == 50
        assert enriched["llm"]["is_ai_evaluation"] is True


def test_missing_signals_keep_semantic_contribution_at_exactly_twenty_percent():
    original = analysis_fixture(missing=True)
    enriched = enrich_analysis(original, provider=FixtureProvider(), model="fixture-local")
    candidate = enriched["candidates"][0]
    assert candidate["score"] == 60
    assert candidate["effective_weights"]["semantic"] == 0.2
    assert candidate["effective_weights"]["audio"] == candidate["effective_weights"]["visual"] == 0
    assert math.isclose(
        sum(value for key, value in candidate["effective_weights"].items() if key != "semantic"),
        0.8,
    )
    assert candidate["coverage"] == 0.8
    assert candidate["llm"]["missing_metrics"] == ["audio", "visual"]


def test_no_deterministic_signals_falls_back_integrally():
    original = analysis_fixture()
    for candidate in original["candidates"]:
        candidate["metrics"] = {key: None for key in LLM_WEIGHTS}
        candidate["score"] = None
    provider = FixtureProvider()
    after = enrich_analysis(original, provider=provider, model="fixture-local")
    assert provider.calls == 0
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == "LLM_NO_DETERMINISTIC_SIGNALS"


def test_disabled_has_no_provider_and_keeps_entire_baseline():
    original = analysis_fixture()
    after = enrich_analysis(original, provider=None, model="")
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["status"] == "DISABLED"


@pytest.mark.parametrize(
    "metric,value",
    [
        ("semantic", 1.01),
        ("semantic", -0.1),
        ("semantic", float("nan")),
        ("hook", True),
        ("coherence", "0.8"),
    ],
)
def test_invalid_judgment_keeps_all_scores(metric, value):
    def invalid(response, calls):
        response["evaluations"][0][metric] = value
        return response

    original = analysis_fixture()
    after = enrich_analysis(original, provider=FixtureProvider(invalid), model="fixture-local")
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == "LLM_RESPONSE_INVALID"


@pytest.mark.parametrize("case", ["missing", "unknown", "duplicate", "extra", "empty_reason"])
def test_response_ids_and_explanations_must_match_entire_batch(case):
    def invalid(response, calls):
        evaluations = response["evaluations"]
        if case == "missing":
            evaluations.pop()
        elif case == "unknown":
            evaluations[0]["candidate_id"] = "unknown"
        elif case == "duplicate":
            evaluations[1]["candidate_id"] = evaluations[0]["candidate_id"]
        elif case == "extra":
            evaluations[0]["execute_command"] = "not-allowed"
        else:
            evaluations[0]["reasons"] = ["   "]
        return response

    original = analysis_fixture()
    after = enrich_analysis(original, provider=FixtureProvider(invalid), model="fixture-local")
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["applied"] is False


def test_successful_first_batch_is_not_published_when_later_batch_fails():
    def partial(response, calls):
        if calls == 2:
            response["evaluations"] = []
        return response

    original, provider = analysis_fixture(count=9), FixtureProvider(partial)
    after = enrich_analysis(original, provider=provider, model="fixture-local")
    assert provider.calls == 2
    assert after["candidates"] == original["candidates"]
    assert all(candidate["metrics"]["semantic"] is None for candidate in after["candidates"])


def test_deadline_after_provider_returns_preserves_baseline():
    def late(response, calls):
        time.sleep(0.02)
        return response

    original = analysis_fixture()
    after = enrich_analysis(
        original, provider=FixtureProvider(late), model="fixture-local", timeout_seconds=0.01
    )
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == "LLM_TIMEOUT"


def test_large_context_is_rejected_without_a_provider_call():
    original, provider = analysis_fixture(), FixtureProvider()
    original["candidates"][0]["text"] = "x" * 4097
    after = enrich_analysis(original, provider=provider, model="fixture-local")
    assert provider.calls == 0
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == "LLM_CONTEXT_LIMIT"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://localhost:11434/", "http://127.0.0.1:11434"),
        ("http://127.0.0.2:1234", "http://127.0.0.2:1234"),
        ("http://[::1]:11434", "http://[::1]:11434"),
        ("https://example.invalid", None),
        ("http://10.0.0.1", None),
        ("http://host.docker.internal:11434", None),
        ("http://ollama:11434", None),
        ("http://2130706433", None),
        ("http://127.0.0.1.example.invalid", None),
    ],
)
def test_only_numeric_loopback_or_normalized_localhost_is_allowed(url, expected):
    assert normalize_local_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://user:password@localhost:11434",
        "http://localhost:11434?token=fictional",
        "http://localhost:11434/#fragment",
        "file:///tmp/data",
        "http://127.0.0.1:0",
        "http://localhost:11434/other",
    ],
)
def test_url_credentials_query_and_invalid_routes_are_rejected(url):
    with pytest.raises(LLMError) as failure:
        normalize_local_url(url)
    assert failure.value.code == "LLM_URL_INVALID"
    assert "password" not in str(failure.value)


def test_remote_adapter_blocks_before_transport_creation(monkeypatch):
    monkeypatch.setattr(
        "workers.llm.providers.httpx.AsyncClient",
        lambda *args, **kwargs: pytest.fail("No network transport is authorized"),
    )
    provider = OpenAICompatibleProvider("https://example.invalid/v1")
    with pytest.raises(LLMError) as failure:
        provider.evaluate({"candidates": "fixture-private-text"}, model="fixture-local")
    assert failure.value.code == "LLM_EXTERNAL_DISABLED"
    original = analysis_fixture()
    assert (
        enrich_analysis(original, provider=provider, model="fixture-local")["candidates"]
        == original["candidates"]
    )


def test_cloud_model_is_blocked_before_model_lookup_or_text_send(monkeypatch):
    monkeypatch.setattr(
        "workers.llm.providers.httpx.AsyncClient",
        lambda *args, **kwargs: pytest.fail("No transport should be created"),
    )
    with pytest.raises(LLMError) as failure:
        OllamaProvider("http://127.0.0.1:11434").evaluate({}, model="fixture:cloud")
    assert failure.value.code == "LLM_CLOUD_DISABLED"


def test_invalid_schema_never_exposes_raw_response_in_exception():
    with pytest.raises(Exception) as failure:
        LLMEvaluation.model_validate({"evaluations": [{"candidate_id": "fixture-private-output"}]})
    assert "fixture-private-output" not in str(failure.value)
