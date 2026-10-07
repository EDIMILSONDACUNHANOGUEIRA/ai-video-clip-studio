"""Local accents derive from accepted grounded zooms, never model-selected assets."""

import copy
import hashlib
import math
import struct
import subprocess
from uuid import UUID

import pytest
from test_ai_editor import FakeLLMProvider

from backend.schemas.editing import (
    EditDecisionList,
    EditingContext,
    EditingDecision,
    EditingOptions,
    EditingSuggestions,
    PauseRemovalAction,
)
from scripts.prepare_sfx import prepare_sfx
from workers.ai_editor import AIEditingDirector, DirectorAgent, EditingRulesEngine, ReviewerAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.sounds import LocalSoundLibrary
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner, MediaError

VIDEO_ID = UUID("00000000-0000-4000-8000-000000000061")


def evidence(starts=(1_000_000,), *, keys=(), duration=120_000_000):
    return EditingContext.model_validate(
        {
            "video_id": VIDEO_ID,
            "source_duration_us": duration,
            "start_us": 0,
            "end_us": duration,
            "segments": [
                {
                    "start_us": start,
                    "end_us": min(duration, start + 2_000_000),
                    "text": "Exemplo fictício.",
                }
                for start in starts
            ],
            "key_segment_indices": list(keys),
        }
    )


def zoom(index, *, scale=1.03):
    return {"type": "zoom", "segment_index": index, "scale": scale, "reason": "Ênfase fictícia."}


def planned(context, suggestions, **changes):
    options = EditingOptions(category="educational", sound_effects=True, **changes)
    provider = FakeLLMProvider({"suggestions": suggestions})
    return options, AIEditingDirector(provider=provider).plan(context, options)


def actions(plan, kind):
    return [decision for decision in plan.timeline if decision.action.type == kind]


def test_model_only_zoom_gains_an_opt_in_canonical_local_accent_and_compiles(tmp_path):
    context = evidence()
    original = context.model_dump_json()
    options, plan = planned(context, [zoom(0)])
    assert plan.llm_status == "applied"
    assert not actions(AIEditingDirector().plan(context, options), "zoom")
    (accent,) = actions(plan, "sound_effect")
    (accepted_zoom,) = actions(plan, "zoom")
    assert accent.start_us == accepted_zoom.start_us == 1_000_000
    assert accent.end_us == 1_250_000
    assert accent.action.origin == "rules"
    assert accent.action.evidence_refs == accepted_zoom.action.evidence_refs == ["segment:0"]
    assert accent.action.asset_id == "soft_impact" and accent.action.volume == 0.08
    assert accent.action.model_reason is None
    root = tmp_path / "local-sounds"
    prepare_sfx(root, write=True)
    compiled = compile_edit(plan, context, options, library=LocalSoundLibrary(root))
    assert len(compiled.sounds) == 1 and compiled.sounds[0].start_us == 1_000_000
    assert ReviewerAgent().review_compilation(plan, context, options, compiled).status == "approved"
    assert context.model_dump_json() == original


@pytest.mark.parametrize("opt_in", [False, True])
def test_sound_effects_require_opt_in_and_a_retained_zoom(opt_in):
    context = evidence()
    options = EditingOptions(category="educational", sound_effects=opt_in)
    plan = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(0)]})).plan(
        context, options
    )
    assert bool(actions(plan, "sound_effect")) is opt_in
    no_zoom = AIEditingDirector(provider=FakeLLMProvider({"suggestions": []})).plan(
        context, options.model_copy(update={"zoom": False})
    )
    assert not actions(no_zoom, "zoom") and not actions(no_zoom, "sound_effect")
    assert EditingOptions().sound_effects is False


@pytest.mark.parametrize(
    "category,intensity,maximum",
    [
        ("educational", "professional", 1),
        ("gameplay", "natural", 1),
        ("gameplay", "dynamic", 3),
        ("motivational", "dynamic", 3),
    ],
)
def test_category_and_intensity_share_the_existing_accent_budget(category, intensity, maximum):
    # Four accepted zooms share a budget, while one model response remains bounded to two.
    context = evidence((0, 30_000_000, 60_000_000, 90_000_000), keys=(0, 1))
    options = EditingOptions(category=category, intensity=intensity, sound_effects=True)
    plan = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(2), zoom(3)]})).plan(
        context, options
    )
    assert plan.llm_status == "applied"
    assert len(actions(plan, "zoom")) == 4
    assert [item.action.origin for item in actions(plan, "zoom")] == [
        "rules",
        "rules",
        "local_llm",
        "local_llm",
    ]
    assert len(actions(plan, "sound_effect")) == maximum
    assert all(
        b.start_us - a.start_us >= 5_000_000
        for a, b in zip(
            actions(plan, "sound_effect"), actions(plan, "sound_effect")[1:], strict=False
        )
    )
    assert plan.category.category == category and plan.category.method == "manual"


def test_rules_accent_keeps_priority_and_empty_model_response_keeps_baseline():
    context = evidence((0, 30_000_000), keys=(1,))
    options, plan = planned(context, [zoom(0)])
    assert len(actions(plan, "zoom")) == 2
    assert [item.start_us for item in actions(plan, "sound_effect")] == [30_000_000]
    baseline = AIEditingDirector().plan(context, options)
    empty = AIEditingDirector(provider=FakeLLMProvider()).plan(context, options)
    assert empty.timeline == baseline.timeline
    assert baseline.profile == empty.profile and baseline.category == empty.category


def test_zoom_rejected_by_spacing_cannot_leave_an_orphan_accent():
    context = evidence((3_000_000, 6_000_000), keys=(1,))
    options, plan = planned(context, [zoom(0)], intensity="dynamic")
    assert plan.llm_status == "applied"
    assert [item.start_us for item in actions(plan, "zoom")] == [3_000_000]
    assert [item.start_us for item in actions(plan, "sound_effect")] == [3_000_000]
    assert plan.timeline != AIEditingDirector().plan(context, options).timeline


def test_existing_rules_zoom_wins_duplicate_model_zoom_without_duplicated_sound():
    context = evidence((0,), keys=(0,))
    _, plan = planned(context, [zoom(0)])
    assert len(actions(plan, "zoom")) == len(actions(plan, "sound_effect")) == 1
    assert actions(plan, "zoom")[0].action.origin == "rules"


def test_zoom_count_budget_discards_later_model_zoom_without_sound():
    context = evidence(tuple(index * 8_000_000 for index in range(13)), keys=tuple(range(12)))
    options = EditingOptions(category="gameplay", intensity="dynamic", sound_effects=True)
    plan = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(12)]})).plan(
        context, options
    )
    assert len(actions(plan, "zoom")) == 12
    assert not any(item.start_us == 96_000_000 for item in plan.timeline)
    assert len(actions(plan, "sound_effect")) == 3


def test_minimum_spacing_applies_even_when_high_energy_zooms_are_closer():
    context = evidence((0, 4_000_000, 8_000_000, 12_000_000), keys=(0, 1))
    options = EditingOptions(category="gameplay", intensity="high_energy", sound_effects=True)
    plan = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(2), zoom(3)]})).plan(
        context, options
    )
    assert plan.llm_status == "applied"
    assert len(actions(plan, "zoom")) == 4
    assert [item.start_us for item in actions(plan, "sound_effect")] == [0, 8_000_000]


def test_sound_interval_respects_clip_end():
    context = evidence((19_900_000,), duration=20_000_000)
    _, plan = planned(context, [zoom(0)])
    (accent,) = actions(plan, "sound_effect")
    assert (accent.start_us, accent.end_us) == (19_900_000, 20_000_000)


@pytest.mark.parametrize(
    "malformed",
    [
        [zoom(0), zoom(99)],
        [
            zoom(0),
            {
                "type": "sound_effect",
                "segment_index": 0,
                "asset_id": "whoosh",
                "reason": "Forbidden model asset.",
            },
        ],
        [{**zoom(0), "asset_id": "click"}],
    ],
)
def test_invalid_model_response_falls_back_atomically_without_new_sound(malformed):
    context = evidence((0, 30_000_000), keys=(1,))
    options, plan = planned(context, malformed)
    baseline = AIEditingDirector().plan(context, options)
    assert plan.llm_status == "fallback" and "LLM_RESPONSE_INVALID" in plan.warnings
    assert plan.timeline == baseline.timeline


def test_more_than_two_grounded_model_suggestions_fall_back_atomically():
    context = evidence((0, 30_000_000, 60_000_000, 90_000_000), keys=(3,))
    options = EditingOptions(category="gameplay", intensity="dynamic", sound_effects=True)
    response = {"suggestions": [zoom(index) for index in range(4)]}
    with pytest.raises(ValueError):
        EditingSuggestions.model_validate(response)
    baseline = AIEditingDirector().plan(context, options)
    plan = AIEditingDirector(provider=FakeLLMProvider(response)).plan(context, options)
    assert plan.llm_status == "fallback" and "LLM_RESPONSE_INVALID" in plan.warnings
    assert plan.timeline == baseline.timeline
    assert plan.profile == baseline.profile and plan.category == baseline.category


def test_compiler_rejects_orphan_sound_after_zoom_is_removed():
    context = evidence()
    options, plan = planned(context, [zoom(0)])
    assert actions(plan, "sound_effect")
    changed = plan.model_copy(
        update={"timeline": [item for item in plan.timeline if item.action.type != "zoom"]}
    )
    with pytest.raises(ValueError, match="Unsafe deterministic"):
        compile_edit(changed, context, options)


@pytest.mark.parametrize(
    "change", [{"volume": 0.12}, {"asset_id": "whoosh"}, {"reason": "Forged justification."}]
)
def test_compiler_rejects_changes_to_rules_selected_sound_parameters(change):
    context = evidence()
    options, plan = planned(context, [zoom(0)])
    assert actions(plan, "sound_effect")
    data = copy.deepcopy(plan.model_dump())
    next(item for item in data["timeline"] if item["action"]["type"] == "sound_effect")[
        "action"
    ].update(change)
    changed = EditDecisionList.model_validate(data)
    with pytest.raises(ValueError, match="Unsafe deterministic"):
        compile_edit(changed, context, options)


def test_rules_merge_does_not_mutate_input_decisions_or_context():
    context = evidence()
    options = EditingOptions(category="educational", sound_effects=True)
    director = AIEditingDirector()
    baseline = director.plan(context, options)
    additions = director.rules.suggestions(
        EditingSuggestions.model_validate({"suggestions": [zoom(0)]}),
        context,
        options,
        baseline.profile,
    )
    before = [item.model_dump_json() for item in additions]
    source = context.model_dump_json()
    merged = EditingRulesEngine().merge_suggestions(
        baseline.timeline, additions, context, options, baseline.profile
    )
    assert any(item.action.type == "sound_effect" for item in merged)
    assert [
        item.model_dump_json() for item in additions
    ] == before and context.model_dump_json() == source


@pytest.mark.parametrize("explicit_sound", [False, True])
def test_manual_zoom_omission_also_skips_its_accent_with_an_honest_audit(tmp_path, explicit_sound):
    context = evidence()
    options, plan = planned(context, [zoom(0)])
    root = tmp_path / "local-sounds"
    prepare_sfx(root, write=True)
    library = LocalSoundLibrary(root)
    zoom_index = next(i for i, item in enumerate(plan.timeline) if item.action.type == "zoom")
    sound_index = next(
        i for i, item in enumerate(plan.timeline) if item.action.type == "sound_effect"
    )
    disabled = [zoom_index, sound_index] if explicit_sound else [zoom_index]
    before = plan.model_dump_json()
    compiled = compile_edit(plan, context, options, library=library, disabled_decisions=disabled)
    assert not compiled.sounds and not any(item.type == "zoom" for item in compiled.effects.items)
    code = "DISABLED_BY_USER" if explicit_sound else "ZOOM_DEPENDENCY_DISABLED"
    assert {"decision": sound_index, "code": code} in compiled.report["skipped_decisions"]
    assert {
        "tool": "sound_effect",
        "decision": sound_index,
        "status": "skipped",
        "code": code,
    } in compiled.report["tools"]["calls"]
    assert (
        ReviewerAgent()
        .review_compilation(plan, context, options, compiled, disabled=disabled)
        .status
        == "approved"
    )
    assert plan.model_dump_json() == before


def test_manual_sound_omission_keeps_zoom_and_cannot_fake_dependency_reason(tmp_path):
    context = evidence()
    options, plan = planned(context, [zoom(0)])
    root = tmp_path / "local-sounds"
    prepare_sfx(root, write=True)
    library = LocalSoundLibrary(root)
    sound_index = next(
        i for i, item in enumerate(plan.timeline) if item.action.type == "sound_effect"
    )
    compiled = compile_edit(
        plan, context, options, library=library, disabled_decisions=[sound_index]
    )
    assert not compiled.sounds and any(item.type == "zoom" for item in compiled.effects.items)
    assert (
        ReviewerAgent()
        .review_compilation(plan, context, options, compiled, disabled=[sound_index])
        .status
        == "approved"
    )
    compiled.report["skipped_decisions"][0]["code"] = "ZOOM_DEPENDENCY_DISABLED"
    with pytest.raises(MediaError) as error:
        ReviewerAgent().review_compilation(plan, context, options, compiled, disabled=[sound_index])
    assert error.value.code == "AI_REVIEW_COMPILATION_REJECTED"


def test_saved_model_zoom_and_accent_replay_with_exact_hash_without_another_model_call(tmp_path):
    context = evidence()
    options = EditingOptions(category="educational", sound_effects=True)
    provider = FakeLLMProvider({"suggestions": [zoom(0)]})
    plan = AIEditingDirector(provider=provider).plan(context, options)
    root = tmp_path / "local-sounds"
    prepare_sfx(root, write=True)
    library = LocalSoundLibrary(root)
    compiled = compile_edit(plan, context, options, library=library)
    (sound,) = compiled.sounds
    replay = DirectorAgent.replay(plan)
    repeated = compile_edit(
        replay.plan,
        context,
        options,
        library=library,
        expected_sounds={"soft_impact": sound.sound.checksum},
        tool_calls=replay.calls,
    )
    assert repeated.sounds == compiled.sounds
    assert repeated.effects == compiled.effects and repeated.report == compiled.report
    assert len(provider.requests) == 1
    tampered_hash = compile_edit(
        replay.plan,
        context,
        options,
        library=library,
        expected_sounds={"soft_impact": "0" * 64},
        tool_calls=replay.calls,
    )
    assert not tampered_hash.sounds
    assert any(
        item["code"] == "SFX_UNAVAILABLE_OR_UNAUTHORIZED"
        for item in tampered_hash.report["skipped_decisions"]
    )


def test_short_zoom_keeps_its_visual_but_not_an_accent_crossing_a_removed_pause():
    document = evidence((2_900_000,)).model_dump()
    document["segments"][0]["end_us"] = 3_000_000
    context = EditingContext.model_validate(document)
    options = EditingOptions(category="educational", sound_effects=True, remove_pauses=True)
    director = AIEditingDirector()
    profile = director.plan(context, options).profile
    pause = EditingDecision(
        start_us=3_100_000,
        end_us=4_000_000,
        action=PauseRemovalAction(
            reason="Pausa fictícia medida.", evidence_refs=["audio:3100000:4000000"]
        ),
    )
    additions = director.rules.suggestions(
        EditingSuggestions.model_validate({"suggestions": [zoom(0)]}), context, options, profile
    )
    merged = director.rules.merge_suggestions([pause], additions, context, options, profile)
    assert any(item.action.type == "zoom" for item in merged)
    assert not any(item.action.type == "sound_effect" for item in merged)


def test_model_zoom_with_missing_asset_skips_only_the_sound_and_is_reviewable(tmp_path):
    context = evidence()
    options, plan = planned(context, [zoom(0)])
    compiled = compile_edit(plan, context, options, library=LocalSoundLibrary(tmp_path))
    assert not compiled.sounds and any(item.type == "zoom" for item in compiled.effects.items)
    assert any(
        item["code"] == "SFX_UNAVAILABLE_OR_UNAUTHORIZED"
        for item in compiled.report["skipped_decisions"]
    )
    assert ReviewerAgent().review_compilation(plan, context, options, compiled).status == "approved"


def test_legitimate_saved_accent_subset_replays_without_reselecting_another_zoom(tmp_path):
    context = evidence((0, 30_000_000), keys=(0, 1))
    options = EditingOptions(category="educational", sound_effects=True)
    director = AIEditingDirector()
    original = director.plan(context, options)
    later_zoom = actions(original, "zoom")[1]
    (later_accent,) = director.rules.canonical_sound_effects(
        [later_zoom], context, original.profile
    )
    saved = original.model_copy(
        update={
            "timeline": sorted(
                [
                    *[item for item in original.timeline if item.action.type != "sound_effect"],
                    later_accent,
                ],
                key=lambda item: item.start_us,
            )
        }
    )
    root = tmp_path / "library"
    prepare_sfx(root, write=True)
    library = LocalSoundLibrary(root)
    checksum = library.resolve("soft_impact").checksum
    replay = DirectorAgent.replay(saved)
    compiled = compile_edit(
        replay.plan,
        context,
        options,
        library=library,
        expected_sounds={"soft_impact": checksum},
        tool_calls=replay.calls,
    )
    assert len(compiled.sounds) == 1 and compiled.sounds[0].start_us == 30_000_000
    assert (
        ReviewerAgent().review_compilation(saved, context, options, compiled).status == "approved"
    )
    assert replay.plan.model_dump_json() == saved.model_dump_json()


def test_deterministic_and_atomic_fallback_remove_orphan_accent_after_measured_pause(tmp_path):
    document = evidence(
        (0, 4_000_000, 8_000_000, 12_000_000), keys=(0, 1, 2, 3), duration=20_000_000
    ).model_dump()
    document["word_timestamps_complete"] = True
    for segment in document["segments"]:
        segment["words"] = [
            {
                "text": "Exemplo",
                "start_us": segment["start_us"],
                "end_us": segment["start_us"] + 50_000,
                "timestamp_source": "asr_word",
            }
        ]
    document["audio"] = {
        "available": True,
        "bins": [
            {
                "start_us": index * 100_000,
                "end_us": (index + 1) * 100_000,
                "rms": 0.001 if 10 <= index < 30 else 0.08,
                "saturation": 0.0,
                "silence": 10 <= index < 30,
            }
            for index in range(200)
        ],
        "pauses": [{"start_us": 1_000_000, "end_us": 3_000_000}],
    }
    context = EditingContext.model_validate(document)
    options = EditingOptions(
        category="gameplay", intensity="high_energy", sound_effects=True, remove_pauses=True
    )
    baseline = AIEditingDirector().plan(context, options)
    fallback = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(99)]})).plan(
        context, options
    )
    assert len(actions(baseline, "pause_removal")) == 1
    assert [item.start_us for item in actions(baseline, "zoom")] == [
        4_000_000,
        8_000_000,
        12_000_000,
    ]
    assert [item.start_us for item in actions(baseline, "sound_effect")] == [4_000_000, 12_000_000]
    assert fallback.llm_status == "fallback" and fallback.timeline == baseline.timeline
    root = tmp_path / "library"
    prepare_sfx(root, write=True)
    for plan in (baseline, fallback):
        compiled = compile_edit(plan, context, options, library=LocalSoundLibrary(root))
        assert len(compiled.sounds) == 2
        assert (
            ReviewerAgent().review_compilation(plan, context, options, compiled).status
            == "approved"
        )


@pytest.mark.parametrize(
    "category,intensity,starts,selected",
    [
        ("educational", "professional", (0, 30_000_000), (0, 1)),
        ("gameplay", "dynamic", (0, 10_000_000, 20_000_000, 30_000_000), (0, 1, 2, 3)),
        ("gameplay", "high_energy", (0, 4_000_000), (0, 1)),
    ],
)
def test_compiler_rejects_forged_accent_count_or_spacing(category, intensity, starts, selected):
    # A legitimate combined EDL may have four zooms; only its model response has a cap of two.
    first_model_index = max(0, len(starts) - 2)
    context = evidence(starts, keys=tuple(range(first_model_index)))
    options = EditingOptions(category=category, intensity=intensity, sound_effects=True)
    director = AIEditingDirector(
        provider=FakeLLMProvider(
            {"suggestions": [zoom(i) for i in range(first_model_index, len(starts))]}
        )
    )
    original = director.plan(context, options)
    assert original.llm_status == "applied"
    zooms = actions(original, "zoom")
    assert len(zooms) == len(starts)
    forged_sounds = [
        director.rules.canonical_sound_effects([zooms[index]], context, original.profile)[0]
        for index in selected
    ]
    forged = original.model_copy(
        update={
            "timeline": sorted(
                [
                    *[item for item in original.timeline if item.action.type != "sound_effect"],
                    *forged_sounds,
                ],
                key=lambda item: item.start_us,
            )
        }
    )
    with pytest.raises(ValueError, match="Unsafe deterministic sound budget"):
        compile_edit(forged, context, options)


@pytest.mark.real_media
def test_model_zoom_accent_reaches_actual_mp4_only_in_the_approved_audio_window(
    tmp_path, media_paths
):
    ffmpeg, ffprobe = media_paths
    source = tmp_path / "fictitious-llm-zoom-silent.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x20405f:size=320x180:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    context = evidence((500_000,), duration=2_000_000)
    options = EditingOptions(
        category="educational", captions=False, caption_emphasis=False, sound_effects=True
    )
    plan = AIEditingDirector(provider=FakeLLMProvider({"suggestions": [zoom(0)]})).plan(
        context, options
    )
    assert plan.llm_status == "applied" and not actions(
        AIEditingDirector().plan(context, options), "zoom"
    )
    root = tmp_path / "library"
    prepare_sfx(root, write=True)
    compiled = compile_edit(plan, context, options, library=LocalSoundLibrary(root))
    assert len(compiled.sounds) == 1 and compiled.sounds[0].start_us == 500_000
    assert ReviewerAgent().review_compilation(plan, context, options, compiled).status == "approved"
    runner = FFmpegRunner(ffmpeg, ffprobe, 60, cpu_threads=2)
    output = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "fictitious-llm-accent.mp4",
        start_us=0,
        end_us=2_000_000,
        crop={"mode": "fit"},
        effects=compiled.effects,
        sounds=compiled.sounds,
    )
    assert ReviewerAgent().review_render(compiled, output, expected_audio=True).status == "approved"
    runner.decode(tmp_path / "fictitious-llm-accent.mp4")
    decoded = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-threads",
            "2",
            "-i",
            output["path"],
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    samples = struct.unpack(f"<{len(decoded) // 4}f", decoded)
    assert len(samples) >= 96_000
    active = samples[26_400:31_200]
    assert max(abs(value) for value in active) > 0.006
    assert math.sqrt(sum(value * value for value in active) / len(active)) > 0.001
    assert max(abs(value) for value in samples) < 0.025
    assert max(abs(value) for value in samples[:19_200]) < 0.0001
    assert max(abs(value) for value in samples[48_000:96_000]) < 0.0001
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
