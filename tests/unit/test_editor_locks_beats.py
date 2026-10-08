"""Locks, smart cut/captions in the AI boundary and beat sync; fictitious data only."""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest

from backend.schemas.editing import EditingOptions
from backend.schemas.editor_controls import EditorLocks
from workers.ai_editor import DirectorAgent
from workers.ai_editor.beat_sync import beat_grid, edit_events, plan_beat_sync
from workers.ai_editor.editor_controls import locked_decisions, restore_locked_fields

PROJECT = UUID(int=700)


def rhythm(tempo=120.0, phase=100_000, count=24):
    period = round(60_000_000 / tempo)
    return {
        "version": "energy-onsets-v1", "status": "regular_pulse", "tempo_bpm": tempo,
        "regularity": 0.95, "onsets_us": [phase + i * period for i in range(count)],
        "sampled_duration_us": 30_000_000, "energy_rms": 0.2,
    }


def test_beat_grid_recovers_tempo_phase_and_rejects_unreliable_pulse():
    grid = beat_grid(rhythm())
    assert grid["period_us"] == 500_000 and grid["phase_us"] == 100_000
    assert grid["grid_fit"] == 1.0
    assert beat_grid({**rhythm(), "status": "unreliable"}) is None
    # Phases spread evenly over the beat period: no grid explains them.
    scattered = {**rhythm(), "onsets_us": [0, 583_000, 1_166_000, 1_750_000, 2_333_000, 2_916_000]}
    assert beat_grid(scattered) is None


def test_beat_sync_aligns_music_to_existing_cuts_only_for_rhythmic_categories():
    grid = beat_grid(rhythm())
    events = [1_230_000, 3_230_000, 5_730_000]
    report = plan_beat_sync(grid, events, category="gameplay",
                            output_duration_us=20_000_000, music_duration_us=60_000_000)
    assert report["applied"] and report["cuts_moved"] == 0
    assert report["aligned_events"] == 3
    offset = report["music_offset_us"]
    assert all(((e + offset - 100_000) % 500_000) in (0,) for e in events)
    for category in ("podcast", "interview", "educational"):
        blocked = plan_beat_sync(grid, events, category=category,
                                 output_duration_us=20_000_000, music_duration_us=60_000_000)
        assert not blocked["applied"]
        assert blocked["code"] == "BEAT_SYNC_NOT_APPROPRIATE_FOR_CATEGORY"
    short = plan_beat_sync(grid, events, category="vlog",
                           output_duration_us=20_000_000, music_duration_us=20_000_000)
    assert not short["applied"] or short["music_offset_us"] == 0


def test_edit_events_use_output_cuts_zooms_and_transition_midpoints():
    edl = {"output_duration_us": 10_000_000, "intervals": [
        {"output_start_us": 0}, {"output_start_us": 4_000_000}]}
    effects = [{"type": "zoom", "start_us": 6_000_000, "end_us": 7_000_000},
               {"type": "transition", "start_us": 8_000_000, "end_us": 8_200_000},
               {"type": "caption_emphasis", "start_us": 1, "end_us": 2}]
    assert edit_events(edl, effects) == [4_000_000, 6_000_000, 8_100_000]


def decision(kind, start, end):
    return SimpleNamespace(start_us=start, end_us=end, action=SimpleNamespace(type=kind))


def test_locks_disable_matching_decisions_and_restore_fields():
    plan = SimpleNamespace(timeline=[
        decision("caption", 0, 20_000_000), decision("zoom", 1_000_000, 2_000_000),
        decision("caption_emphasis", 3_000_000, 3_300_000),
        decision("visual_asset", 9_000_000, 10_000_000),
        decision("transition", 12_000_000, 12_200_000),
    ])
    locks = EditorLocks(crop=True, scenes=[{"start_us": 11_000_000, "end_us": 13_000_000}])
    disabled, report = locked_decisions(plan, locks)
    assert disabled == [1, 4]
    assert {r["code"] for r in report} == {"CROP_LOCKED", "SCENE_LOCKED"}
    original = {"crop_mode": "center", "zoom": 1.1, "crop_x": 0.3, "caption_style": "Bold"}
    changed = {"crop_mode": "auto", "zoom": 1, "crop_x": None, "crop_y": 0.5,
               "caption_style": "Podcast"}
    assert restore_locked_fields(changed, original, locks) == ["crop"]
    assert changed["crop_mode"] == "center" and "crop_y" not in changed
    assert changed["caption_style"] == "Podcast"
    assert locked_decisions(plan, EditorLocks()) == ([], [])


def words(start, text):
    return [{"text": t, "start_us": start + i * 400_000, "end_us": start + i * 400_000 + 350_000,
             "timestamp_source": "asr_word"} for i, t in enumerate(text.split())]


def transcript():
    segments = []
    for start, text in ((0, "Atenção isso é importante."), (4_000_000, "Depois vem o exemplo."),
                        (9_000_000, "Python é essencial para dados.")):
        items = words(start, text)
        segments.append({"start_us": start, "end_us": items[-1]["end_us"], "text": text,
                         "words": items})
    return {"status": "COMPLETED", "segments": segments, "quality": {"word_timestamps": "complete"}}


def run(monkeypatch, tmp_path, document, options):
    import workers.tasks.ai_editing as task

    monkeypatch.setattr(task.DirectorAgent, "from_settings", lambda _: DirectorAgent())
    monkeypatch.setattr(task, "ProjectSoundLibrary", lambda *args: None)

    @contextmanager
    def sessions():
        yield SimpleNamespace(scalars=lambda _: [], get=lambda *_: None)

    target = {"clip_id": str(UUID(int=1)), "revision_id": str(UUID(int=2)), "document": document}
    return target, task.prepare_ai_edit(
        target, transcript(), None,
        configuration={"ai_edit_options": options.model_dump(mode="json"), "ai_edit_controls": {}},
        settings=SimpleNamespace(ai_editor_enabled=True, analysis_timeout_seconds=120,
                                 sfx_library_root="fictional", cut_safe_margin_ms=120),
        sessions=sessions, duration=20_000_000, video_id=UUID(int=3), original_job_id=UUID(int=4),
        job_id=UUID(int=5), project_id=PROJECT, workspace=tmp_path,
        verified_path=lambda *_: None, remaining=lambda seconds: seconds,
        cancelled=lambda: False, audio_origin_us=0,
    )


BASE = {"start_us": 4_100_000, "end_us": 11_000_000, "captions": None, "music_asset_id": None,
        "caption_style": "Minimal", "font_size": 52, "max_words": 7, "crop_mode": "center",
        "zoom": 1, "crop_x": None, "crop_y": None, "caption_x": 0.5, "caption_y": 0.82}


def test_ai_edit_applies_smart_cut_and_smart_captions(monkeypatch, tmp_path):
    options = EditingOptions(category="educational", smart_cut=True, smart_captions=True)
    target, (compiled, report, _, new) = run(monkeypatch, tmp_path, dict(BASE), options)
    document = target["document"]
    controls = report["specialized_agents"]["editor_controls"]
    assert new and controls["smart_cut"]["applied"]
    assert document["start_us"] == 4_000_000 - 120_000
    assert document["end_us"] >= 9_000_000 + 4 * 400_000 + 350_000 + 120_000 - 1
    assert compiled.edl["source_start_us"] == document["start_us"]
    smart = document["editor"]["smart_captions"]
    assert smart["keyword_emphasis"] is True and smart["emoji"] is False
    assert document["caption_style"] == "Bold"  # educational profile


def test_smart_caption_manual_toggles_are_respected_on_followup_edits(monkeypatch,tmp_path):
    options=EditingOptions(category="motivational",smart_captions=True,caption_emphasis=False)
    target,_=run(monkeypatch,tmp_path,dict(BASE),options)
    assert not target["document"]["editor"]["smart_captions"]["keyword_emphasis"]
    second=tmp_path/"second"
    second.mkdir()
    target,_=run(monkeypatch,second,target["document"],EditingOptions(category="motivational",smart_captions=False))
    assert "smart_captions" not in (target["document"].get("editor") or {})


def test_ai_edit_respects_caption_crop_and_scene_locks(monkeypatch, tmp_path):
    locks = {"captions": True, "crop": True, "audio": False, "broll": False,
             "scenes": [{"start_us": 9_000_000, "end_us": 11_000_000}]}
    document = {**BASE, "start_us": 0, "end_us": 11_000_000, "editor": {"locks": locks}}
    options = EditingOptions(category="educational", smart_captions=True, smart_cut=True)
    target, (compiled, report, _, _) = run(monkeypatch, tmp_path, document, options)
    result = target["document"]
    for key in ("caption_style", "font_size", "max_words", "crop_mode", "zoom"):
        assert result[key] == BASE[key]
    assert "smart_captions" not in result["editor"]
    assert result["end_us"] == 11_000_000  # end boundary touches a locked scene
    timeline = report["proposal"]["timeline"]
    zooms = [i for i, d in enumerate(timeline) if d["action"]["type"] == "zoom"]
    assert set(zooms) <= set(report["controls"]["disabled_decisions"])
    assert not set(zooms) & set(compiled.report["applied_decisions"])
    lock_report = report["specialized_agents"]["editor_controls"]["locks"]
    assert set(lock_report["restored_fields"]) == {"captions", "crop"}


@pytest.mark.parametrize("flag", ["smart_cut", "smart_zoom", "smart_captions", "beat_sync"])
def test_new_ai_options_are_hidden_from_legacy_hashes_when_off(flag):
    assert flag not in EditingOptions().model_dump()
    assert EditingOptions(**{flag: True}).model_dump()[flag] is True
