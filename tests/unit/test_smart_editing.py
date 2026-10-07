"""SmartZoom and SmartCut on fictitious evidence; no models or media are used."""

from uuid import UUID

from backend.schemas.editing import EditingContext, EditingOptions
from backend.schemas.understanding import VisualContext
from workers.ai_editor import AIEditingDirector, EditingRulesEngine
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.smart_zoom import MIN_SPACING_US, SmartZoomPlanner
from workers.pacing.smart_cut import cuts_inside_words, plan_smart_cut
from workers.rendering.effects import video_effect_filter

VIDEO = UUID("00000000-0000-4000-8000-000000000077")


def segment(start, text, *, words=None):
    tokens = words or text.split()
    step = 400_000
    return {
        "start_us": start,
        "end_us": start + step * len(tokens),
        "text": text,
        "words": [
            {"text": t, "start_us": start + i * step, "end_us": start + i * step + 350_000,
             "timestamp_source": "asr_word"}
            for i, t in enumerate(tokens)
        ],
    }


def evidence(segments, *, scenes=None, duration=60_000_000, loud=()):
    bins = [
        {"start_us": i * 500_000, "end_us": (i + 1) * 500_000,
         "rms": 0.3 if any(a <= i * 500_000 < b for a, b in loud) else 0.1,
         "saturation": 0.0, "silence": False}
        for i in range(duration // 500_000)
    ]
    return EditingContext.model_validate({
        "video_id": VIDEO, "source_duration_us": duration, "start_us": 0, "end_us": duration,
        "word_timestamps_complete": True, "segments": segments,
        "scenes": scenes or [{"start_us": 0, "end_us": duration, "change_score": 0.0}],
        "audio": {"available": True, "bins": bins, "pauses": []},
    })


def visual(time_us, height):
    return VisualContext.model_validate({
        "frames": [{"time_us": time_us, "reasons": ["coverage"], "brightness": 0.5,
                    "faces": [{"x": 0.3, "y": 0.2, "width": 0.4, "height": height}],
                    "sha256": "a" * 64}],
        "face_detection_available": True,
    })


def emphatic_segments(count, gap=3_000_000):
    return [segment(i * gap, f"Isso é importante demais {i}!") for i in range(count)]


def test_smart_zoom_is_sparse_spaced_and_budgeted():
    context = evidence(emphatic_segments(20), loud=[(0, 60_000_000)])
    profile = editing_profile("gameplay", "high_energy")
    decisions, report = SmartZoomPlanner().plan(context, profile, None, frozenset({"importante"}))
    starts = [d.start_us for d in decisions]
    assert 1 <= len(decisions) <= 4
    assert all(b - a >= MIN_SPACING_US for a, b in zip(starts, starts[1:], strict=False))
    assert report["skipped"].get("spacing", 0) + report["skipped"].get("budget", 0) > 0


def test_smart_zoom_skips_calm_or_close_up_moments():
    calm = evidence([segment(0, "um texto qualquer sem destaque")])
    assert SmartZoomPlanner().plan(calm, editing_profile("podcast", "professional"))[0] == []
    close = evidence([segment(0, "Atenção isso é importante!")])
    decisions, report = SmartZoomPlanner().plan(
        close, editing_profile("podcast", "professional"), visual(500_000, 0.6),
        frozenset({"importante", "atencao"}),
    )
    assert decisions == [] and report["skipped"]["already_close_up"] == 1


def test_smart_zoom_respects_scene_cuts():
    context = evidence(
        [segment(0, "Atenção agora é importante mesmo pessoal ok!")],
        scenes=[{"start_us": 0, "end_us": 1_000_000, "change_score": 0.9},
                {"start_us": 1_000_000, "end_us": 60_000_000, "change_score": 0.9}],
    )
    decisions, _ = SmartZoomPlanner().plan(
        context, editing_profile("podcast", "professional"), None, frozenset({"importante"})
    )
    assert decisions and decisions[0].start_us >= 1_600_000


def test_smart_zoom_plan_compiles_with_eased_ramps():
    context = evidence(emphatic_segments(6, gap=8_000_000), loud=[(0, 60_000_000)])
    options = EditingOptions(category="educational", smart_zoom=True)
    plan = AIEditingDirector().plan(context, options)
    zooms = [d for d in plan.timeline if d.action.type == "zoom"]
    assert zooms and all("Zoom contextual" in d.action.reason for d in zooms)
    compiled = compile_edit(plan, context, options)
    effects = [e for e in compiled.effects.items if e.type == "zoom"]
    assert effects and all(e.ramp_us > 0 for e in effects)
    assert "clip((in_time-" in video_effect_filter(compiled.effects)
    legacy = EditingOptions(category="educational")
    legacy_effects = compile_edit(AIEditingDirector().plan(context, legacy), context, legacy).effects
    assert "ramp_us" not in legacy_effects.model_dump_json()
    assert "clip(" not in video_effect_filter(legacy_effects)
    assert "smart_zoom" not in legacy.model_dump()


def test_rules_keep_legacy_zoom_when_smart_zoom_is_off():
    context = evidence(emphatic_segments(2, gap=20_000_000))
    profile = editing_profile("educational", "professional")
    decisions, _ = EditingRulesEngine().plan(context, EditingOptions(category="educational"), profile)
    zooms = [d for d in decisions if d.action.type == "zoom"]
    assert zooms and all("Zoom contextual" not in d.action.reason for d in zooms)


def transcript():
    return {"segments": [
        segment(1_000_000, "Primeira frase termina aqui."),
        segment(3_500_000, "Segunda frase, com vírgula, continua"),
        segment(7_000_000, "Final da fala."),
    ]}


def test_smart_cut_moves_boundaries_out_of_words_with_margin():
    plan = plan_smart_cut(transcript(), start_us=3_700_000, end_us=7_200_000,
                          source_duration_us=20_000_000, safe_margin_us=120_000)
    assert cuts_inside_words(transcript(), 3_700_000, 7_200_000) == ["START_INSIDE_WORD", "END_INSIDE_WORD"]
    assert cuts_inside_words(transcript(), plan["start_us"], plan["end_us"]) == []
    assert plan["changed"] and "sentence_end" in plan["start_reasons"]
    assert plan["start_us"] == 3_500_000 - 120_000
    words = [w for s in transcript()["segments"] for w in s["words"]]
    for point in (plan["start_us"], plan["end_us"]):
        assert all(point <= w["start_us"] - 120_000 or point >= w["end_us"] + 120_000
                   or point == w["start_us"] - 120_000 for w in words)


def test_smart_cut_prefers_scene_boundary_and_never_exceeds_limits():
    scenes = [{"start_us": 6_500_000, "end_us": 20_000_000}]
    plan = plan_smart_cut(transcript(), start_us=6_200_000, end_us=8_000_000,
                          source_duration_us=20_000_000, scenes=scenes)
    assert "scene_boundary" in plan["start_reasons"]
    assert 0 < plan["end_us"] - plan["start_us"] <= 120_000_000
    silent = plan_smart_cut({"segments": []}, start_us=0, end_us=5_000_000,
                            source_duration_us=10_000_000)
    assert not silent["changed"] and "NO_SPEECH_EVIDENCE_BOUNDARIES_PRESERVED" in silent["warnings"]


def test_smart_cut_api_suggests_without_saving(client, auth, application, project_id):
    from tests.unit.test_editor_controls_api import seeded_clip

    clip_id = seeded_clip(application, project_id, transcript())
    response = client.post(f"/v1/clips/{clip_id}/smart-cut",
                           json={"start_us": 3_700_000, "end_us": 7_200_000}, headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["applied"] is False and body["issues_after"] == []
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json()["revision"] == 1
