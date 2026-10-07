"""Grounding, time projection and optional local asset safety on fictitious data."""

import copy
import hashlib
import json
import wave
from uuid import uuid4

import numpy as np
import pytest
from test_ai_editor import context, measured_audio

from backend.schemas.editing import EditDecisionList, EditingOptions
from workers.ai_editor import AIEditingDirector
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.sounds import LocalSoundLibrary
from workers.captions.renderer import CaptionRenderer
from workers.tasks.ai_editing import finalize_ai_report


def sound_library(root, **changes):
    root.mkdir(exist_ok=True)
    path = root / "effect.wav"
    samples = (np.sin(np.arange(14400) * 2 * np.pi * 880 / 48000) * 20000).astype("<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    entry = {
        "id": "soft_impact",
        "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "license": "owned",
        "author": "Fictitious test generator",
        "origin": "Synthetic sinusoid generated in this test",
        "authorization_declared": True,
    }
    entry.update(changes)
    (root / "manifest.json").write_text(json.dumps({"version": 1, "assets": [entry]}))
    return LocalSoundLibrary(root)


def test_projection_and_protected_source_are_independent():
    evidence = context(audio=measured_audio())
    options = EditingOptions(category="educational", remove_pauses=True)
    plan = AIEditingDirector().plan(evidence, options)
    before = plan.model_dump_json()
    compiled = compile_edit(plan, evidence, options)
    assert compiled.edl["output_duration_us"] == 17_300_000
    assert compiled.edl["intervals"][1]["source_start_us"] == 4_850_000
    assert compiled.edl["intervals"][1]["output_start_us"] == 2_150_000
    assert plan.model_dump_json() == before and evidence.audio.pauses[0].start_us == 2_000_000


@pytest.mark.parametrize("category", ["storytelling", "news", "tutorial"])
def test_narrative_pause_removal_never_reaches_renderer(category):
    evidence = context(audio=measured_audio())
    options = EditingOptions(category=category, remove_pauses=True)
    compiled = compile_edit(AIEditingDirector().plan(evidence, options), evidence, options)
    assert compiled.edl["output_duration_us"] == 20_000_000


@pytest.mark.parametrize(
    "field,value", [("video_id", uuid4()), ("clip_id", uuid4()), ("source_duration_us", 21_000_000)]
)
def test_forged_source_identity_rejected(field, value):
    evidence, options = context(), EditingOptions(category="educational")
    plan = AIEditingDirector().plan(evidence, options).model_copy(update={field: value})
    with pytest.raises(ValueError):
        compile_edit(plan, evidence, options)


def test_forged_evidence_and_pause_rejected_against_trusted_measurements():
    evidence, options = (
        context(audio=measured_audio()),
        EditingOptions(category="educational", remove_pauses=True),
    )
    plan = AIEditingDirector().plan(evidence, options)
    changed = copy.deepcopy(plan.model_dump(mode="json"))
    word = next(e for e in changed["evidence"] if e["ref"].startswith("word:"))
    word["text"] = "Invented"
    for d in changed["timeline"]:
        if (
            d["action"]["type"] == "caption_emphasis"
            and word["ref"] in d["action"]["evidence_refs"]
        ):
            d["action"]["words"] = ["Invented"]
    with pytest.raises(ValueError):
        compile_edit(EditDecisionList.model_validate_json(json.dumps(changed)), evidence, options)
    no_audio = evidence.model_copy(update={"audio": None})
    with pytest.raises(ValueError, match="Unsafe deterministic"):
        compile_edit(plan, no_audio, options)


def test_disabled_actions_and_unknown_alignment_cannot_execute():
    evidence, options = context(), EditingOptions(category="educational")
    plan = AIEditingDirector().plan(evidence, options)
    with pytest.raises(ValueError, match="disabled"):
        compile_edit(plan, evidence, options.model_copy(update={"zoom": False}))
    changed = evidence.model_dump()
    changed["segments"][0]["words"][0]["timestamp_source"] = "unknown"
    with pytest.raises(ValueError, match="aligned"):
        compile_edit(plan, type(evidence).model_validate(changed), options)


def test_local_sound_missing_and_replay_are_conservative(tmp_path):
    evidence, options = context(), EditingOptions(category="educational", sound_effects=True)
    plan = AIEditingDirector().plan(evidence, options)
    unavailable = compile_edit(plan, evidence, options, library=LocalSoundLibrary(tmp_path))
    assert not unavailable.sounds and unavailable.report["skipped_decisions"][0]["code"].startswith(
        "SFX_"
    )
    library = sound_library(tmp_path)
    compiled = compile_edit(plan, evidence, options, library=library)
    assert len(compiled.sounds) == 1 and "path" not in compiled.report["sounds"][0]
    assert not compile_edit(plan, evidence, options, library=library, expected_sounds={}).sounds
    assert not compile_edit(
        plan, evidence, options, library=library, expected_sounds={"soft_impact": "0" * 64}
    ).sounds


@pytest.mark.parametrize(
    "change",
    [
        {"file": "../effect.wav"},
        {"file": "C:/secret.wav"},
        {"file": "https://example.invalid/audio.wav"},
        {"sha256": "0" * 64},
        {"authorization_declared": False},
        {"license": "unknown"},
        {"license": "CC-BY-NC-4.0"},
        {"author": ""},
    ],
)
def test_catalog_refuses_unsafe_or_unlicensed_entries(tmp_path, change):
    assert sound_library(tmp_path, **change).resolve("soft_impact") is None


def test_emphasis_colors_only_actual_word_and_does_not_inject_ass(tmp_path):
    word = {
        "start_us": 500_000,
        "end_us": 900_000,
        "text": r"{\pos(0,0)}SQL",
        "timestamp_source": "asr_word",
    }
    next_word = {
        "start_us": 900_000,
        "end_us": 1_300_000,
        "text": "exemplo",
        "timestamp_source": "asr_word",
    }
    result = CaptionRenderer().write(
        tmp_path / "captions",
        start_us=0,
        end_us=2_000_000,
        words=[word, next_word],
        emphasis=[{k: word[k] for k in ("start_us", "end_us", "text")}],
    )
    text = open(result["paths"]["ass"], encoding="utf-8").read()
    assert "0:00:00.50,0:00:00.90" in text and r"{\pos(0,0)}" not in text
    assert text.count(r"\1c") == 2 and "｛＼pos(0,0)｝SQL" in text
    assert r"\1c" not in open(result["paths"]["srt"], encoding="utf-8").read()


@pytest.mark.parametrize("manual", [True, False])
def test_report_records_caption_fallback_instead_of_claiming_missing_effects(tmp_path, manual):
    evidence, options = context(), EditingOptions(category="educational")
    plan = AIEditingDirector().plan(evidence, options)
    compiled = compile_edit(plan, evidence, options)
    rendered = CaptionRenderer().write(
        tmp_path / "report-captions",
        start_us=0,
        end_us=20_000_000,
        words=[
            {
                "start_us": 0,
                "end_us": 2_000_000,
                "text": "Texto manual",
                "timestamp_source": "manual",
            }
        ]
        if manual
        else [],
        emphasis=[
            {"start_us": e.start_us, "end_us": e.end_us, "text": e.text}
            for e in compiled.effects.items
            if e.type == "caption_emphasis"
        ],
    )
    report = {"proposal": plan.model_dump(mode="json"), "compilation": compiled.report}
    finalize_ai_report(report, {"captions": rendered, "output_duration_us": 20_000_000})
    applied = {plan.timeline[i].action.type for i in report["compilation"]["applied_decisions"]}
    assert "caption_emphasis" not in applied and ("caption" in applied) is manual
    assert report["compilation"]["executed"] is True
    assert any(
        s["code"] == "CAPTION_NOT_PRESENT_OR_NOT_ALIGNED"
        for s in report["compilation"]["skipped_decisions"]
    )
