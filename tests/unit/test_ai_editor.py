"""Fictional evidence only; no external APIs, production data or model inference."""

import copy
import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.schemas.editing import (
    EditDecisionList,
    EditingContext,
    EditingOptions,
    EditingSuggestions,
)
from workers.ai_editor import (
    AIEditingDirector,
    CategoryDetector,
    EditingRulesEngine,
    build_editing_context,
)
from workers.ai_editor.profiles import PRESETS, editing_profile
from workers.llm import LLMError, LLMProvider, OllamaProvider, OpenAICompatibleProvider

VIDEO_ID = UUID("00000000-0000-4000-8000-000000000011")


def context_document():
    return {
        "video_id": VIDEO_ID,
        "source_duration_us": 20_000_000,
        "start_us": 0,
        "end_us": 20_000_000,
        "word_timestamps_complete": True,
        "segments": [
            {
                "start_us": 0,
                "end_us": 2_000_000,
                "text": "Importante conceito",
                "words": [
                    {
                        "text": text,
                        "start_us": index * 1_000_000,
                        "end_us": (index + 1) * 1_000_000,
                        "timestamp_source": "asr_word",
                    }
                    for index, text in enumerate(["Importante", "conceito"])
                ],
            },
            {
                "start_us": 5_000_000,
                "end_us": 7_000_000,
                "text": "Exemplo para aprender",
                "words": [
                    {
                        "text": "Exemplo",
                        "start_us": 5_000_000,
                        "end_us": 7_000_000,
                        "timestamp_source": "asr_word",
                    }
                ],
            },
        ],
        "scenes": [{"start_us": 0, "end_us": 20_000_000, "change_score": 0.0}],
    }


def context(**changes):
    value = context_document()
    value.update(changes)
    return EditingContext.model_validate(value)


def measured_audio():
    return {
        "available": True,
        "bins": [
            {
                "start_us": index * 100_000,
                "end_us": (index + 1) * 100_000,
                "rms": 0.001 if 20 <= index < 50 else 0.08,
                "saturation": 0.0,
                "silence": 20 <= index < 50,
            }
            for index in range(200)
        ],
        "pauses": [{"start_us": 2_000_000, "end_us": 5_000_000}],
    }


class FakeLLMProvider(LLMProvider):
    name, is_local = "fake", True

    def __init__(self, response=None, *, error=None, local=True):
        self.response = {"suggestions": []} if response is None else response
        self.error, self.is_local, self.requests = error, local, []

    def evaluate(self, request, *, model, timeout_seconds=15):
        raise AssertionError("AI editing must not change clip scoring")

    def generate_structured_output(self, request, *, schema, model, timeout_seconds=15):
        self.requests.append(copy.deepcopy(request))
        assert schema is EditingSuggestions
        if self.error:
            raise self.error
        return copy.deepcopy(self.response)


def suggestion(**changes):
    value = {
        "type": "zoom",
        "segment_index": 1,
        "scale": 1.08,
        "reason": "Trecho fictício com exemplo do conceito.",
    }
    value.update(changes)
    return value


def timeline(plan, action):
    return [item for item in plan.timeline if item.action.type == action]


@pytest.mark.parametrize(
    "category,text",
    [
        ("podcast", "Podcast: conversa deste episódio."),
        ("gameplay", "Gameplay desta partida contra o boss."),
        ("educational", "Vamos aprender este conceito na aula com um exemplo."),
        ("storytelling", "Era uma vez uma história, naquele dia algo aconteceu."),
        ("motivational", "Persista, acredite e não desista."),
        ("vlog", "Vlog do meu dia e da minha rotina de viagem."),
        ("interview", "Entrevista com pergunta e resposta do entrevistado."),
        ("technology", "Tecnologia: Python, SQL, software e servidor cloud."),
        ("news", "Notícia e reportagem no jornal."),
        ("tutorial", "Tutorial passo a passo: clique no primeiro passo."),
    ],
)
def test_category_uses_observed_semantics_and_reports_uncalibrated_confidence(category, text):
    observed = context(segments=[{"start_us": 0, "end_us": 10_000_000, "text": text}])
    result = CategoryDetector().detect(observed)
    assert result.category == category
    assert 0 < result.confidence <= 0.9 and result.confidence_calibrated is False
    assert result.method == "heuristic" and result.evidence
    assert "people" in result.missing_signals and result.features.people_count is None


@pytest.mark.parametrize(
    "text", ["Texto genérico fictício.", "Podcast gameplay", "game game game", "SQL"]
)
def test_ambiguous_or_repeated_generic_signals_do_not_invent_category(text):
    observed = context(segments=[{"start_us": 0, "end_us": 2_000_000, "text": text}])
    result = CategoryDetector().detect(observed)
    assert result.category == "unknown" and result.confidence == 0


def test_manual_choice_overrides_conflicting_semantics():
    result = AIEditingDirector().plan(
        context(), EditingOptions(category="gameplay", intensity="soft")
    )
    assert result.category.category == "gameplay" and result.category.method == "manual"
    assert result.profile.caption_style == "Dynamic" and result.profile.music_volume == 0.10
    assert result.profile.sfx_frequency == "rare"


def test_unavailable_signals_remain_none_and_no_semantics_means_no_guess():
    result = CategoryDetector().detect(context(segments=[], scenes=[]))
    assert result.missing_signals == ["transcript", "scenes", "audio", "people"]
    assert result.features.mean_rms is None and result.features.scene_changes_per_minute is None
    assert result.category == "unknown"


def test_measured_features_corroborate_semantics_without_pretending_to_be_vad():
    result = CategoryDetector().detect(context(audio=measured_audio(), people_count=2))
    expected = (0.001 * 3 + 0.08 * 17) / 20
    assert result.features.mean_rms == pytest.approx(expected)
    assert result.features.people_count == 2 and result.features.transcript_words_per_second == 0.25
    assert "audio" not in result.missing_signals


def test_profiles_bound_intensity_without_changing_music_or_speech_rules():
    for category in PRESETS:
        soft, dynamic, high = [
            editing_profile(category, intensity) for intensity in ("soft", "dynamic", "high")
        ]
        assert soft.zoom_interval_us > dynamic.zoom_interval_us > high.zoom_interval_us
        assert 1 < soft.max_zoom_scale < dynamic.max_zoom_scale < high.max_zoom_scale <= 1.25
        assert soft.music_volume == dynamic.music_volume == high.music_volume
        assert soft.preserve_pauses == dynamic.preserve_pauses == high.preserve_pauses
    assert editing_profile("podcast", "dynamic").music_volume == 0.04
    assert editing_profile("educational", "dynamic").music_volume == 0.07
    assert editing_profile("motivational", "dynamic").music_volume == 0.12


def test_rule_plan_is_explainable_serializable_and_does_not_mutate_source():
    source = context()
    before = source.model_dump()
    plan = AIEditingDirector().plan(source)
    assert EditDecisionList.model_validate_json(plan.model_dump_json()) == plan
    assert (
        plan.planning_only
        and plan.unit == "microseconds"
        and plan.timeline_basis == "canonical_video"
    )
    assert source.model_dump() == before
    assert plan.category.category == "educational"
    assert [item.action.words for item in timeline(plan, "caption_emphasis")] == [
        ["Importante"],
        ["conceito"],
    ]
    assert all(item.action.reason and item.action.evidence_refs for item in plan.timeline)
    assert len(timeline(plan, "zoom")) == 1
    assert (
        plan.audio_policy.normalization == "not_assessed"
        and not plan.audio_policy.music_asset_selected
    )


def test_disabled_options_remove_only_requested_effects():
    plan = AIEditingDirector().plan(
        context(), EditingOptions(captions=False, zoom=False, remove_pauses=False)
    )
    assert plan.timeline == []


def test_empty_transcript_produces_no_invented_effects_or_music():
    plan = AIEditingDirector().plan(context(segments=[]))
    assert plan.timeline == [] and plan.category.category == "unknown"


def test_missing_word_alignment_does_not_create_emphasis_or_keyword_zoom():
    data = context_document()
    data["segments"][0]["words"][0].update(start_us=None, end_us=None, timestamp_source="unknown")
    data["segments"][0]["words"][1].update(timestamp_source="unknown")
    plan = AIEditingDirector().plan(EditingContext.model_validate(data))
    assert not timeline(plan, "caption_emphasis") and not timeline(plan, "zoom")
    assert "WORD_ALIGNMENT_UNAVAILABLE" in plan.warnings
    assert timeline(plan, "caption")


def test_real_measured_pause_preserves_asr_words_padding_and_exact_source_origin():
    observed = context(audio=measured_audio())
    plan = AIEditingDirector().plan(
        observed, EditingOptions(category="podcast", remove_pauses=True)
    )
    cut = timeline(plan, "pause_removal")
    assert len(cut) == 1 and (cut[0].start_us, cut[0].end_us) == (2_150_000, 4_850_000)
    assert cut[0].action.requires_review
    assert all(
        cut[0].end_us <= word.start_us or cut[0].start_us >= word.end_us
        for segment in observed.segments
        for word in segment.words
    )


@pytest.mark.parametrize(
    "case,warning",
    [
        ("unmeasured", "AUDIO_MEASUREMENTS_REQUIRED"),
        ("narrative", "NARRATIVE_PAUSES_PRESERVED"),
        ("dramatic", "DRAMATIC_PAUSE_PRESERVED"),
        ("scene", "SCENE_BOUNDARY_PAUSE_PRESERVED"),
        ("speech", "segment_without_complete_asr_words_protected"),
    ],
)
def test_unsafe_or_protected_pauses_are_preserved(case, warning):
    data = context_document()
    data["audio"] = measured_audio()
    category = "podcast"
    if case == "unmeasured":
        data["audio"] = None
    elif case == "narrative":
        category = "storytelling"
    elif case == "dramatic":
        data["dramatic_pauses"] = [{"start_us": 3_000_000, "end_us": 4_000_000}]
    elif case == "scene":
        data["scenes"] = [
            {"start_us": 0, "end_us": 3_000_000, "change_score": 0.0},
            {"start_us": 3_000_000, "end_us": 20_000_000, "change_score": 0.8},
        ]
    else:
        data["word_timestamps_complete"] = False
        data["segments"][0]["end_us"] = 5_000_000
    plan = AIEditingDirector().plan(
        EditingContext.model_validate(data), EditingOptions(category=category, remove_pauses=True)
    )
    assert not timeline(plan, "pause_removal")
    assert warning in plan.warnings


def test_false_pause_suggestion_without_continuous_low_energy_is_not_a_cut():
    data = measured_audio()
    data["bins"][30]["silence"] = False
    plan = AIEditingDirector().plan(
        context(audio=data), EditingOptions(category="podcast", remove_pauses=True)
    )
    assert not timeline(plan, "pause_removal")
    assert "pause_without_continuous_low_energy_skipped" in plan.warnings


def test_adapter_reuses_artifacts_but_does_not_treat_pacing_suggestions_as_measurements():
    data = context_document()
    transcript = {
        "status": "COMPLETED",
        "segments": data["segments"],
        "quality": {"word_timestamps": "complete"},
        "timeline": {
            "basis": "canonical_video",
            "unit": "microseconds",
            "source_origin_us": -400_000,
        },
    }
    analysis = {
        "scenes": data["scenes"],
        "visual_analysis": {"face_frames": 48},
        "pacing": {
            "suggestions": [
                {"start_us": 2_000_000, "end_us": 5_000_000, "kind": "LOW_ENERGY_PAUSE"}
            ]
        },
    }
    before = copy.deepcopy((transcript, analysis))
    observed = build_editing_context(
        transcript,
        analysis,
        video_id=VIDEO_ID,
        source_duration_us=20_000_000,
        start_us=1_000_000,
        end_us=8_000_000,
    )
    assert observed.people_count is None and observed.audio is None
    assert observed.segments[0].start_us == 0  # Canonical; no offset added twice.
    assert (transcript, analysis) == before
    plan = AIEditingDirector().plan(
        observed, EditingOptions(category="podcast", remove_pauses=True)
    )
    assert not timeline(plan, "pause_removal") and plan.start_us == 1_000_000


def test_adapter_explicit_audio_evidence_enables_measured_planning():
    data = context_document()
    audio = measured_audio()
    audio_result = {
        "available": audio["available"],
        "bins": audio["bins"],
        "suggestions": [{**item, "kind": "LOW_ENERGY_PAUSE"} for item in audio["pauses"]],
    }
    observed = build_editing_context(
        {
            "status": "COMPLETED",
            "segments": data["segments"],
            "quality": {"word_timestamps": "complete"},
        },
        {"scenes": data["scenes"]},
        video_id=VIDEO_ID,
        source_duration_us=20_000_000,
        start_us=0,
        end_us=20_000_000,
        audio_result=audio_result,
    )
    assert timeline(
        AIEditingDirector().plan(observed, EditingOptions(category="podcast", remove_pauses=True)),
        "pause_removal",
    )


def test_llm_can_add_only_grounded_proposals_and_never_override_manual_category():
    provider = FakeLLMProvider({"suggestions": [suggestion()]})
    plan = AIEditingDirector(provider=provider, model="fixture").plan(
        context(), EditingOptions(category="gameplay", intensity="dynamic")
    )
    assert plan.llm_status == "applied" and plan.category.category == "gameplay"
    added = [item for item in plan.timeline if item.action.origin == "local_llm"]
    assert len(added) == 1 and added[0].start_us == 5_000_000 and added[0].action.type == "zoom"
    encoded = json.dumps(provider.requests[0])
    assert str(VIDEO_ID) not in encoded and "video_id" not in encoded
    assert "audio" in provider.requests[0]["missing_signals"]


@pytest.mark.parametrize(
    "response",
    [
        {"suggestions": [suggestion(segment_index=99)]},
        {"suggestions": [suggestion(scale=1.25)]},
        {"suggestions": [suggestion(scale=float("nan"))]},
        {"suggestions": [suggestion(scale=True)]},
        {"suggestions": [suggestion(start_us=0)]},
        {"suggestions": [suggestion(command="ffmpeg -i /private/video.mp4")]},
        {"suggestions": [suggestion(url="http://127.0.0.1/private")]},
        {"suggestions": [suggestion(type="cut")]},
        {"suggestions": [suggestion()] * 13},
        {"category": "gameplay", "suggestions": []},
        "not-json",
        "x" * 131073,
        {"suggestions": [suggestion(), suggestion(segment_index=88)]},
    ],
    ids=[
        "unknown_segment",
        "excessive_zoom",
        "nan",
        "boolean_scale",
        "source_time",
        "command",
        "url",
        "cut",
        "too_many",
        "category_override",
        "malformed",
        "oversized",
        "partial_invalid",
    ],
)
def test_invalid_llm_response_falls_back_atomically_without_changing_rules(response):
    observed = context()
    baseline = AIEditingDirector().plan(observed)
    provider = FakeLLMProvider(response)
    result = AIEditingDirector(provider=provider, model="fixture").plan(observed)
    assert result.llm_status == "fallback" and result.timeline == baseline.timeline
    assert result.evidence == baseline.evidence and result.profile == baseline.profile
    assert any(code.startswith("LLM_") for code in result.warnings)


def test_grounded_llm_word_uses_actual_text_and_timestamps():
    provider = FakeLLMProvider(
        {
            "suggestions": [
                {
                    "type": "caption_emphasis",
                    "segment_index": 1,
                    "word_index": 0,
                    "reason": "Exemplo fictício.",
                }
            ]
        }
    )
    result = AIEditingDirector(provider=provider).plan(context())
    added = [item for item in result.timeline if item.action.origin == "local_llm"]
    assert added[0].action.words == ["Exemplo"]
    assert added[0].action.model_reason == "Exemplo fictício."
    assert (added[0].start_us, added[0].end_us) == (5_000_000, 7_000_000)


def test_disabled_option_and_unaligned_llm_word_cannot_bypass_guard():
    response = {
        "suggestions": [
            {
                "type": "caption_emphasis",
                "segment_index": 0,
                "word_index": 0,
                "reason": "Exemplo fictício.",
            }
        ]
    }
    provider = FakeLLMProvider(response)
    result = AIEditingDirector(provider=provider).plan(context(), EditingOptions(captions=False))
    assert result.llm_status == "fallback" and not timeline(result, "caption_emphasis")
    data = context_document()
    data["segments"][0]["words"][0]["timestamp_source"] = "unknown"
    result = AIEditingDirector(provider=provider).plan(EditingContext.model_validate(data))
    assert result.llm_status == "fallback"


def test_llm_disabled_or_remote_is_never_called():
    provider = FakeLLMProvider(local=False)
    result = AIEditingDirector(provider=provider).plan(context())
    assert provider.requests == [] and "LLM_EXTERNAL_DISABLED" in result.warnings
    provider = FakeLLMProvider()
    result = AIEditingDirector(enabled=False, provider=provider).plan(context())
    assert (
        provider.requests == []
        and result.timeline == []
        and result.warnings == ["AI_EDITOR_DISABLED"]
    )


def test_provider_errors_do_not_expose_private_details_in_plan():
    private = "private-value-not-for-logs"
    provider = FakeLLMProvider(error=RuntimeError(private))
    result = AIEditingDirector(provider=provider).plan(context())
    assert result.llm_status == "fallback" and private not in result.model_dump_json()
    provider = FakeLLMProvider(error=LLMError(private))
    assert AIEditingDirector(provider=provider).plan(context()).warnings == ["LLM_RESPONSE_INVALID"]


def test_oversized_context_falls_back_before_provider_call():
    observed = context(segments=[{"start_us": 0, "end_us": 2_000_000, "text": "a" * 13_000}])
    provider = FakeLLMProvider()
    result = AIEditingDirector(provider=provider).plan(observed)
    assert provider.requests == [] and "LLM_CONTEXT_LIMIT" in result.warnings


@pytest.mark.parametrize("provider", [OllamaProvider, OpenAICompatibleProvider])
def test_structured_http_adapter_blocks_remote_before_serializing_data(provider):
    class NeverSerialize:
        pass

    with pytest.raises(LLMError) as error:
        provider("https://example.invalid").generate_structured_output(
            {"private": NeverSerialize()},
            schema=EditingSuggestions,
            model="fixture",
        )
    assert error.value.code == "LLM_EXTERNAL_DISABLED"


def test_settings_flag_builds_disabled_director_without_creating_provider(settings, monkeypatch):
    monkeypatch.setattr(
        "workers.ai_editor.director.OllamaProvider",
        lambda *args: pytest.fail("No transport expected"),
    )
    settings.ai_editor_enabled = False
    settings.llm_provider = "ollama"
    result = AIEditingDirector.from_settings(settings).plan(context())
    assert result.timeline == [] and result.llm_status == "disabled"


def test_bad_local_provider_configuration_falls_back_without_losing_rules(settings):
    settings.llm_provider = "ollama"
    settings.ollama_url = "http://127.0.0.1/private?forbidden=true"
    result = AIEditingDirector.from_settings(settings).plan(context())
    assert result.llm_status == "fallback" and result.warnings == ["LLM_CONFIGURATION_INVALID"]
    assert result.timeline == AIEditingDirector().plan(context()).timeline


def test_director_settings_use_independent_cpu_budget_without_enabling_scoring(settings):
    settings.director_ollama_enabled = True
    settings.director_ollama_model = "fixture-local"
    director = AIEditingDirector.from_settings(settings)
    assert director.timeout_seconds == 120
    assert director.provider.output_tokens == 256
    assert director.provider.cpu_threads == 2
    assert director.model == "fixture-local"
    assert settings.llm_provider == "disabled"
    request = director._request(
        context(),
        EditingOptions(),
        editing_profile("educational", "professional"),
        director.detector.detect(context()),
    )
    assert request["response_budget"] == {"max_suggestions": 2, "max_reason_characters": 80}


@pytest.mark.parametrize("reason", ["   ", "reason\nwith-control", "reason\x00invalid"])
def test_invalid_llm_explanation_is_rejected_as_data(reason):
    provider = FakeLLMProvider({"suggestions": [suggestion(reason=reason)]})
    result = AIEditingDirector(provider=provider).plan(context())
    assert result.llm_status == "fallback"
    assert result.timeline == AIEditingDirector().plan(context()).timeline


def test_pause_edl_rejects_excessive_removal_and_effects_on_removed_time():
    plan = AIEditingDirector().plan(
        context(audio=measured_audio()), EditingOptions(category="podcast", remove_pauses=True)
    )
    data = json.loads(plan.model_dump_json())
    pause = next(item for item in data["timeline"] if item["action"]["type"] == "pause_removal")
    pause.update(start_us=3_000_000, end_us=19_000_000)
    pause["action"]["evidence_refs"] = ["audio:3000000:19000000"]
    data["evidence"].append(
        {"ref": "audio:3000000:19000000", "start_us": 3_000_000, "end_us": 19_000_000}
    )
    with pytest.raises(ValidationError, match="preservation limits"):
        EditDecisionList.model_validate_json(json.dumps(data))
    data = json.loads(plan.model_dump_json())
    data["timeline"].append(
        {
            "start_us": 3_000_000,
            "end_us": 4_000_000,
            "action": {
                "type": "zoom",
                "scale": 1.08,
                "reason": "Fictício.",
                "evidence_refs": ["segment:0"],
            },
        }
    )
    data["evidence"][0].update(start_us=0, end_us=5_000_000)
    data["timeline"] = sorted(data["timeline"], key=lambda item: item["start_us"])
    with pytest.raises(ValidationError):
        EditDecisionList.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    "change",
    [
        {"start_us": -1},
        {"end_us": 20_000_001},
        {"start_us": True},
        {"end_us": "20000000"},
        {"source_duration_us": 0},
        {"people_count": -1},
        {"key_segment_indices": [99]},
        {"key_segment_indices": [0, 0]},
    ],
)
def test_invalid_context_is_rejected_before_decisions(change):
    with pytest.raises(ValidationError):
        context(**change)


@pytest.mark.parametrize(
    "case",
    [
        "outside",
        "unknown_action",
        "command",
        "missing_evidence",
        "wrong_word",
        "zoom_cap",
        "duplicate",
        "wrong_unit",
        "not_proposal",
        "unsorted",
    ],
)
def test_edl_rejects_invalid_or_untrusted_timeline(case):
    data = json.loads(AIEditingDirector().plan(context()).model_dump_json())
    first = data["timeline"][0]
    emphasis = next(
        item for item in data["timeline"] if item["action"]["type"] == "caption_emphasis"
    )
    zoom = next(item for item in data["timeline"] if item["action"]["type"] == "zoom")
    if case == "outside":
        first["end_us"] = 20_000_001
    elif case == "unknown_action":
        first["action"]["type"] = "sound_effect"
    elif case == "command":
        first["action"]["shell"] = "forbidden"
    elif case == "missing_evidence":
        first["action"]["evidence_refs"] = ["segment:999"]
    elif case == "wrong_word":
        emphasis["action"]["words"] = ["invented"]
    elif case == "zoom_cap":
        zoom["action"]["scale"] = 1.25
    elif case == "duplicate":
        data["timeline"].insert(0, copy.deepcopy(first))
    elif case == "wrong_unit":
        data["unit"] = "seconds"
    elif case == "not_proposal":
        data["planning_only"] = False
    else:
        data["timeline"].reverse()
    with pytest.raises(ValidationError):
        EditDecisionList.model_validate_json(json.dumps(data))


def test_one_global_effect_budget_filters_excess_without_random_effects():
    data = context_document()
    data["end_us"] = data["source_duration_us"] = 120_000_000
    data["scenes"] = []
    data["segments"] = [
        {
            "start_us": i * 3_000_000,
            "end_us": i * 3_000_000 + 2_000_000,
            "text": "Importante",
            "words": [
                {
                    "text": "Importante",
                    "start_us": i * 3_000_000,
                    "end_us": i * 3_000_000 + 2_000_000,
                    "timestamp_source": "asr_word",
                }
            ],
        }
        for i in range(40)
    ]
    observed = EditingContext.model_validate(data)
    options = EditingOptions(category="gameplay", intensity="high")
    profile = editing_profile("gameplay", "high")
    decisions, _ = EditingRulesEngine().plan(observed, options, profile)
    result = AIEditingDirector().plan(observed, options)
    assert decisions == result.timeline
    assert len(timeline(result, "zoom")) <= 12 and len(timeline(result, "caption_emphasis")) == 24
    assert all(
        b.start_us - a.start_us >= profile.zoom_interval_us
        for a, b in zip(timeline(result, "zoom"), timeline(result, "zoom")[1:], strict=False)
    )
