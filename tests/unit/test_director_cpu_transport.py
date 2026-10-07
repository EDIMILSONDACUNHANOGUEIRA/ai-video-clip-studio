"""Lossless transport and bounded editing budgets; no inference or personal media."""

import copy
import json

import httpx
import pytest
from pydantic import ValidationError

from backend.core.settings import Settings
from backend.schemas.editing import EditingSuggestions
from workers.ai_editor.director import AIEditingDirector
from workers.llm import LLMError, OllamaProvider
from workers.llm.providers import _structured_messages


def fictional_request():
    return {
        "category": "educational",
        "profile": {"max_zoom_scale": 1.1},
        "options": {"zoom": True, "caption_emphasis": True},
        "segments": [
            {
                "segment_index": 9,
                "text": "Texto completo, inclusive conteúdo que difere das palavras alinhadas.",
                "words": [
                    {"word_index": index, "text": text, "aligned": aligned}
                    for index, text, aligned in [
                        (7, " palavra ", True),
                        (11, "literal", False),
                        (17, "referência", True),
                        (22, "parcial", False),
                    ]
                ],
            }
        ],
        "understanding": {
            "audio": {
                "available": True,
                "mean_rms": 0.03,
                "peak_rms": 0.1,
                "pauses": [{"start_us": 20, "end_us": 30}],
            },
            "missing_signals": ["objects", "emotion"],
            "visual": {
                "face_detection_available": True,
                "warnings": [],
                "frames": [
                    {
                        "time_us": index * 1000,
                        "reasons": ["coverage"],
                        "brightness": 0.3333333333333333,
                        "faces": [{"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4}],
                        **({"change_from_previous": 0.123456789} if index else {}),
                    }
                    for index in range(5)
                ],
            },
        },
    }


def expand_tables(wire):
    result = copy.deepcopy(wire)
    for segment in result.get("segments", []):
        words = segment["words"]
        if isinstance(words, dict):
            segment["words"] = [
                {
                    key: value
                    for key, value in zip(words["columns"], row, strict=True)
                    if value is not None
                }
                for row in words["rows"]
            ]
    frames = result.get("understanding", {}).get("visual", {}).get("frames")
    if isinstance(frames, dict):
        result["understanding"]["visual"]["frames"] = [
            {
                key: value
                for key, value in zip(frames["columns"], row, strict=True)
                if value is not None
            }
            for row in frames["rows"]
        ]
    return result


def test_transport_tables_preserve_full_transcript_sparse_indices_and_every_measurement():
    request = fictional_request()
    original = copy.deepcopy(request)
    wire = json.loads(_structured_messages(request)[-1]["content"])
    assert isinstance(wire["segments"][0]["words"], dict)
    assert wire["segments"][0]["words"]["columns"] == ["word_index", "text", "aligned"]
    assert isinstance(wire["understanding"]["visual"]["frames"], dict)
    assert expand_tables(wire) == original
    assert request == original
    assert len(json.dumps(wire).encode()) < len(json.dumps(request).encode())


@pytest.mark.parametrize("change", ["unknown_field", "explicit_null"])
def test_unrecognized_or_null_values_pass_through_instead_of_being_dropped(change):
    request = fictional_request()
    if change == "unknown_field":
        request["segments"][0]["words"][0]["future_evidence"] = "preserve"
    else:
        request["understanding"]["visual"]["frames"][0]["change_from_previous"] = None
    before = copy.deepcopy(request)
    wire = json.loads(_structured_messages(request)[-1]["content"])
    assert expand_tables(wire) == before
    assert request == before


def test_compaction_never_changes_the_canonical_grammar_references():
    request = fictional_request()
    provider = OllamaProvider("http://127.0.0.1:11434")
    before = provider._editor_format(request, EditingSuggestions)
    _structured_messages(request)
    after = provider._editor_format(request, EditingSuggestions)
    assert after == before
    assert after["$defs"]["SuggestedEmphasis"]["properties"]["segment_index"]["enum"] == [9]
    assert after["$defs"]["SuggestedEmphasis"]["properties"]["word_index"]["enum"] == [7, 17]


def test_compaction_preserves_the_existing_context_limit_without_truncation():
    request = fictional_request()
    request["segments"][0]["text"] = "x" * 13000
    before = copy.deepcopy(request)
    with pytest.raises(LLMError) as error:
        _structured_messages(request)
    assert error.value.code == "LLM_CONTEXT_LIMIT" and request == before


def mock_provider(calls):
    def reply(status, document):
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(document).encode()))

    def handler(request):
        calls.append(json.loads(request.content))
        if request.url.path == "/api/show":
            return reply(200, {"details": {"format": "gguf"}})
        return reply(
            200, {"done": True, "done_reason": "stop", "message": {"content": '{"suggestions":[]}'}}
        )

    return OllamaProvider(
        "http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
        output_tokens=256,
        cpu_threads=2,
    )


@pytest.mark.parametrize("budget", [120, 180])
def test_editing_provider_accepts_the_bounded_cold_cpu_budget_without_changing_context_or_retention(
    budget,
):
    calls = []
    result = mock_provider(calls).generate_structured_output(
        fictional_request(),
        schema=EditingSuggestions,
        model="fixture-local",
        timeout_seconds=budget,
    )
    assert result.suggestions == []
    assert calls[-1]["options"] == {
        "temperature": 0,
        "num_predict": 256,
        "num_ctx": 16384,
        "num_thread": 2,
    }
    assert calls[-1]["keep_alive"] == "0s"


@pytest.mark.parametrize("budget", [181, 0, True, float("inf"), float("nan")])
def test_invalid_editing_provider_budget_is_rejected_before_transport(budget):
    calls = []
    with pytest.raises(LLMError) as error:
        mock_provider(calls).generate_structured_output(
            fictional_request(),
            schema=EditingSuggestions,
            model="fixture-local",
            timeout_seconds=budget,
        )
    assert error.value.code == "LLM_TIMEOUT_INVALID" and calls == []


@pytest.mark.parametrize("budget", [61, 120, 180])
def test_scoring_keeps_the_original_sixty_second_limit(budget):
    calls = []
    with pytest.raises(LLMError) as error:
        mock_provider(calls).evaluate({}, model="fixture-local", timeout_seconds=budget)
    assert error.value.code == "LLM_TIMEOUT_INVALID" and calls == []


@pytest.mark.parametrize("budget", [120, 180])
def test_director_accepts_only_the_configured_bounded_editor_budget(budget):
    assert AIEditingDirector(timeout_seconds=budget).timeout_seconds == budget


def test_director_rejects_a_budget_above_the_editor_ceiling():
    with pytest.raises(ValueError):
        AIEditingDirector(timeout_seconds=181)


def test_settings_offer_the_cpu_budget_with_a_finite_ceiling_without_extending_global_limits(
    settings,
):
    assert Settings.model_fields["director_timeout_seconds"].default == 120
    assert settings.analysis_timeout_seconds == 120 and settings.job_timeout_seconds == 3600
    values = settings.model_dump()
    assert (
        Settings.model_validate(
            {**values, "director_timeout_seconds": 180}
        ).director_timeout_seconds
        == 180
    )
    with pytest.raises(ValidationError):
        Settings.model_validate({**values, "director_timeout_seconds": 181})


def visual_request():
    request = fictional_request()
    request["options"] = {
        "zoom": False,
        "caption_emphasis": False,
        "creative_presets": True,
        "local_visual_assets": True,
    }
    request["creative_presets"] = ["color_grade"]
    request["visual_catalog"] = [
        {
            "artifact_id": "00000000-0000-4000-8000-000000000702",
            "kind": "video",
            "topic": "technology",
            "eligible_segment_indices": [9],
        },
        {
            "artifact_id": "00000000-0000-4000-8000-000000000703",
            "kind": "image",
            "topic": "education",
            "eligible_segment_indices": [9],
        },
    ]
    return request


def visual_provider(content, calls):
    def handler(request):
        calls.append(json.loads(request.content))
        document = (
            {"details": {"format": "gguf"}}
            if request.url.path == "/api/show"
            else {"done": True, "done_reason": "stop", "message": {"content": json.dumps(content)}}
        )
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(document).encode()))

    return OllamaProvider(
        "http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
        output_tokens=256,
        cpu_threads=2,
    )


def test_ollama_uses_short_catalog_indices_and_restores_only_the_original_owned_uuid():
    request = visual_request()
    original = copy.deepcopy(request)
    calls = []
    response = visual_provider(
        {
            "suggestions": [
                {
                    "type": "visual_asset",
                    "catalog_index": 1,
                    "segment_index": 9,
                    "reason": "Supports the lesson.",
                }
            ]
        },
        calls,
    ).generate_structured_output(
        request, schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
    )
    assert response.suggestions[0].artifact_id == original["visual_catalog"][1]["artifact_id"]
    wire = json.loads(calls[-1]["messages"][-1]["content"])
    assert wire["visual_catalog"] == [
        {
            "catalog_index": index,
            **{key: value for key, value in item.items() if key != "artifact_id"},
        }
        for index, item in enumerate(original["visual_catalog"])
    ]
    assert "catalog_index" in calls[-1]["messages"][0]["content"]
    assert all(
        item["artifact_id"] not in json.dumps(calls[-1]) for item in original["visual_catalog"]
    )
    branches = calls[-1]["format"]["properties"]["suggestions"]["items"]["anyOf"]
    visuals = [
        item
        for item in branches
        if item.get("properties", {}).get("type", {}).get("const") == "visual_asset"
    ]
    assert [item["properties"]["catalog_index"]["enum"] for item in visuals] == [[0], [1]]
    assert all(item["properties"]["segment_index"]["enum"] == [9] for item in visuals)
    assert all(
        "artifact_id" not in item["properties"] and item["additionalProperties"] is False
        for item in visuals
    )
    assert set(calls[-1]["format"]["$defs"]) == {"SuggestedCreativePreset"}
    assert request == original


@pytest.mark.parametrize(
    "changes",
    [
        {"catalog_index": True},
        {"catalog_index": "0"},
        {"catalog_index": -1},
        {"catalog_index": 2},
        {"segment_index": 0},
        {"segment_index": True},
        {"artifact_id": "00000000-0000-4000-8000-000000000702"},
        {"path": "C:/private.mp4"},
        {"url": "https://example.com/private"},
        {"command": "ffmpeg arbitrary"},
    ],
)
def test_compact_visual_response_rejects_unknown_indices_ungrounded_evidence_and_injection(changes):
    calls = []
    suggestion = {
        "type": "visual_asset",
        "catalog_index": 0,
        "segment_index": 9,
        "reason": "Supports the lesson.",
        **changes,
    }
    with pytest.raises(LLMError) as error:
        visual_provider({"suggestions": [suggestion]}, calls).generate_structured_output(
            visual_request(), schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
        )
    assert error.value.code == "LLM_RESPONSE_INVALID"


def test_empty_compact_response_is_valid_and_not_replaced_with_forced_effects():
    calls = []
    result = visual_provider({"suggestions": []}, calls).generate_structured_output(
        visual_request(), schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
    )
    assert result.suggestions == []


@pytest.mark.parametrize(
    "catalog_index,segment_index,valid", [(1, 27, True), (0, 27, False), (1, 9, False)]
)
def test_compact_catalog_preserves_the_per_asset_binding_for_sparse_original_indices(
    catalog_index, segment_index, valid
):
    request = visual_request()
    request["segments"].append(
        {"segment_index": 27, "text": "Another complete evidence segment.", "words": []}
    )
    request["visual_catalog"][1]["eligible_segment_indices"] = [27]
    calls = []
    provider = visual_provider(
        {
            "suggestions": [
                {
                    "type": "visual_asset",
                    "catalog_index": catalog_index,
                    "segment_index": segment_index,
                    "reason": "Supports this topic.",
                }
            ]
        },
        calls,
    )
    if valid:
        response = provider.generate_structured_output(
            request, schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
        )
        assert response.suggestions[0].artifact_id == request["visual_catalog"][1]["artifact_id"]
        assert response.suggestions[0].segment_index == 27
    else:
        with pytest.raises(LLMError) as error:
            provider.generate_structured_output(
                request, schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
            )
        assert error.value.code == "LLM_RESPONSE_INVALID"
    branches = calls[-1]["format"]["properties"]["suggestions"]["items"]["anyOf"]
    visual = [
        item
        for item in branches
        if item.get("properties", {}).get("type", {}).get("const") == "visual_asset"
    ]
    assert [item["properties"]["segment_index"]["enum"] for item in visual] == [[9], [27]]


def test_one_valid_suggestion_does_not_survive_an_invalid_compact_visual_response():
    calls = []
    content = {
        "suggestions": [
            {
                "type": "creative_preset",
                "name": "color_grade",
                "segment_index": 9,
                "reason": "Clarifies this lesson.",
            },
            {
                "type": "visual_asset",
                "catalog_index": 7,
                "segment_index": 9,
                "reason": "Unknown catalog entry.",
            },
        ]
    }
    with pytest.raises(LLMError) as error:
        visual_provider(content, calls).generate_structured_output(
            visual_request(), schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
        )
    assert error.value.code == "LLM_RESPONSE_INVALID"


@pytest.mark.parametrize(
    "change", ["duplicate_id", "foreign_index", "extra_path", "bool_index", "too_many"]
)
def test_compact_catalog_fails_closed_if_the_trusted_transport_contract_is_changed(change):
    request = visual_request()
    if change == "duplicate_id":
        request["visual_catalog"][1]["artifact_id"] = request["visual_catalog"][0]["artifact_id"]
    elif change == "foreign_index":
        request["visual_catalog"][0]["eligible_segment_indices"] = [8]
    elif change == "extra_path":
        request["visual_catalog"][0]["path"] = "C:/private.mp4"
    elif change == "bool_index":
        request["visual_catalog"][0]["eligible_segment_indices"] = [True]
    else:
        request["visual_catalog"] *= 3
    calls = []
    with pytest.raises(LLMError) as error:
        visual_provider({"suggestions": []}, calls).generate_structured_output(
            request, schema=EditingSuggestions, model="fixture-local", timeout_seconds=120
        )
    assert error.value.code == "LLM_CONTEXT_INVALID"
    assert len(calls) == 1 and "messages" not in calls[0]
