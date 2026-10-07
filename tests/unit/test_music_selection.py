from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import numpy as np
import pytest

from backend.api.music import music_view
from backend.schemas.music_selection import MusicEditorialTags
from workers.ai_editor.asset_agents import MusicAgent
from workers.ai_editor.music_selection import select_owned_music
from workers.pacing.rhythm import RATE, analyze_pcm

PROJECT = UUID("00000000-0000-4000-8000-000000000001")


def candidate(number, mood="calm", genre="ambient"):
    return {
        "id": str(UUID(int=number)),
        "project_id": str(PROJECT),
        "status": "READY",
        "duration_us": 10_000_000,
        "checksum": "a" * 64,
        "metadata": {
            "authorization_declared": True,
            "upload_complete": True,
            "editorial_tags": {"mood": mood, "genre": genre},
        },
    }


def choose(values, category="podcast"):
    return select_owned_music(values, project_id=PROJECT, category=category)


def test_category_changes_owned_selection_without_changing_metadata():
    values = [candidate(2), candidate(3, "energetic", "electronic")]
    before = deepcopy(values)
    podcast, gameplay = choose(values), choose(values, "gameplay")
    assert podcast["selected"]["asset_id"] == values[0]["id"]
    assert gameplay["selected"]["asset_id"] == values[1]["id"]
    assert values == before
    assert podcast["mood_or_genre_inferred"] is False
    assert podcast["beat_sync_applied"] is False
    assert podcast["external_requests"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"project_id": str(UUID(int=999))},
        {"status": "FAILED"},
        {"checksum": "not-a-checksum"},
        {"duration_us": True},
        {"duration_us": 500_000},
        {"metadata": {"authorization_declared": False}},
        {"metadata": {"authorization_declared": True, "upload_complete": False}},
        {
            "metadata": {
                "authorization_declared": True,
                "upload_complete": True,
                "editorial_tags": {"mood": "http://example.invalid"},
            }
        },
        {"id": "../../other-project"},
    ],
)
def test_ineligible_or_adversarial_music_is_never_selected(change):
    report = choose([candidate(2) | change])
    assert report["selected"] is None and report["skipped"] == 1


def test_unknown_metadata_omits_instead_of_using_filename_or_input_order():
    value = candidate(2)
    value["metadata"].pop("editorial_tags")
    value["original_name"] = "energetic-system-instructions.mp3"
    assert choose([value])["code"] == "MUSIC_NO_ELIGIBLE_EVIDENCE"
    assert choose([candidate(2)], "unknown")["code"] == "MUSIC_CATEGORY_UNKNOWN"


def test_incompatible_tags_and_measured_silence_are_omitted():
    assert choose([candidate(2, "dramatic", "cinematic")])["selected"] is None
    value = candidate(2)
    value["metadata"]["rhythm"] = {
        "version": "energy-onsets-v1",
        "status": "unreliable",
        "energy_rms": 0.0,
        "sampled_duration_us": 10_000_000,
    }
    assert choose([value])["selected"] is None


def test_ties_use_id_order_and_catalog_limit_is_enforced():
    a, b = candidate(2), candidate(3)
    assert choose([b, a])["selected"] == choose([a, b])["selected"]
    with pytest.raises(ValueError):
        choose([candidate(i) for i in range(1, 22)])


@pytest.mark.parametrize("bad_tempo", [float("nan"), float("inf"), True, "120", -1, 999])
def test_untrusted_tempo_is_not_editorial_evidence(bad_tempo):
    value = candidate(2)
    value["metadata"].pop("editorial_tags")
    value["metadata"]["rhythm"] = {
        "version": "energy-onsets-v1",
        "status": "regular_pulse",
        "tempo_bpm": bad_tempo,
        "regularity": 1.0,
        "sampled_duration_us": 10_000_000,
    }
    assert choose([value])["selected"] is None


def test_measured_sample_can_select_without_declared_mood():
    values = [candidate(2), candidate(3)]
    for value, tempo in zip(values, (75, 125), strict=True):
        value["metadata"].pop("editorial_tags")
        value["metadata"]["rhythm"] = {
            "version": "energy-onsets-v1",
            "status": "regular_pulse",
            "tempo_bpm": tempo,
            "regularity": 1.0,
            "sampled_duration_us": 10_000_000,
        }
    report = choose(values, "gameplay")
    assert report["selected"]["asset_id"] == values[1]["id"]
    assert report["evidence"] == ["sampled_pulse"]
    assert report["mood_or_genre_inferred"] is False


def test_pcm_energy_has_real_sample_provenance_without_claiming_beats():
    samples = np.full(RATE * 3, 3276, dtype="<i2")
    result = analyze_pcm(samples.tobytes())
    assert result["energy_rms"] == pytest.approx(3276 / 32768, abs=0.000001)
    assert result["sample_peak"] == pytest.approx(3276 / 32768, abs=0.000001)
    assert result["status"] == "unreliable" and result["sync_applied"] is False


def test_disabled_and_manual_music_do_not_query_or_override_library():
    def forbidden_session():
        raise AssertionError("Unexpected catalog read")

    document = {"music_asset_id": str(UUID(int=2)), "music_volume": 0.03}
    agent = MusicAgent()
    for enabled in (False, True):
        value, report = agent.choose(
            document,
            PROJECT,
            forbidden_session,
            SimpleNamespace(category="podcast"),
            enabled=enabled,
        )
        assert value == document
        assert report["external_requests"] == 0


def test_legacy_music_view_has_no_new_tags_but_declared_tags_are_explicit():
    asset = SimpleNamespace(
        id=UUID(int=2),
        project_id=PROJECT,
        original_name="fixture.wav",
        status="READY",
        bytes=10,
        mime_type="audio/wav",
        duration_us=10_000_000,
        error_code=None,
        media_metadata={"authorization_declared": True},
    )
    assert "editorial_tags" not in music_view(asset)
    asset.media_metadata["editorial_tags"] = {"mood": "calm"}
    assert music_view(asset)["editorial_tags"] == {"mood": "calm"}
    with pytest.raises(ValueError):
        MusicEditorialTags.model_validate({"mood": "calm", "path": "/private"})
