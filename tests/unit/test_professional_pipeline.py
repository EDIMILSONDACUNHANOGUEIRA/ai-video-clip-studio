"""Orchestration/error tests with explicitly fake media/model implementations."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.schemas.advanced_editing import AdvancedEditingOptions
from backend.schemas.advanced_quality import ProfessionalQualityReport, QualityCheck
from workers.advanced import pipeline
from workers.advanced.pipeline import ProfessionalPipeline, exported_srt_cues
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaAbort, MediaError


def configured(tmp_path, **overrides):
    return SimpleNamespace(
        ffmpeg_path="fixture-ffmpeg",
        ffprobe_path="fixture-ffprobe",
        analysis_timeout_seconds=30,
        audio_analysis_timeout_seconds=60,
        professional_quality_enabled=True,
        professional_thumbnails_enabled=True,
        pyannote_model_directory=None,
        **overrides,
    )


def result_fixture(tmp_path):
    path = tmp_path / "export.mp4"
    path.write_bytes(b"explicitly fake immutable export")
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,600\nFala de teste\n\n", encoding="utf-8")
    edl = edit_decision_list(5_000_000, 7_000_000, None)
    return {
        "path": str(path),
        "output_duration_us": 2_000_000,
        "edit_decision_list": edl,
        "caption_paths": {"srt": str(srt)},
        "captions": {"style": {"x": 0.5, "y": 0.82}},
    }, edl


def quality_report(status):
    return ProfessionalQualityReport(
        status=status,
        decoded=status != "FAIL",
        checks=[QualityCheck(code="FIXTURE_CHECK", status=status, message="Resultado simulado.")],
    )


def test_srt_parser_keeps_actual_output_times_and_only_bounded_text(tmp_path):
    srt = tmp_path / "captions.srt"
    srt.write_bytes(
        b"1\r\n00:00:00,120 --> 00:00:02,340\r\nLinha um\r\nLinha dois\r\n\r\n2\r\n01:02:03,004 --> 01:02:04,005\r\nOutra\r\n"
    )
    assert exported_srt_cues(srt) == [
        {"start_us": 120000, "end_us": 2340000, "text": "Linha um Linha dois"},
        {"start_us": 3723004000, "end_us": 3724005000, "text": "Outra"},
    ]
    assert exported_srt_cues(None) == []


@pytest.mark.parametrize(
    "content",
    [
        "not srt",
        "1\n00:99:00,000 --> 00:00:01,000\nInvalid",
        "1\n00:00:00.000 --> 00:00:01,000\nInvalid",
        "1\n00:00:00,000 --> 00:00:01,000\n" + "x" * 2001,
    ],
)
def test_srt_parser_rejects_malformed_output(content, tmp_path):
    path = tmp_path / "captions.srt"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        exported_srt_cues(path)


def test_no_options_does_not_generate_files_or_call_media_models(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("An opt-out render must not run expensive professional work")

    for name in ("media_sha256", "prepare_voice_pcm", "bake_color_cube"):
        monkeypatch.setattr(pipeline, name, forbidden)
    monkeypatch.setattr(pipeline.QualityAgent, "run", forbidden)
    monkeypatch.setattr(pipeline.ThumbnailAgent, "generate", forbidden)
    monkeypatch.setattr(pipeline.VoiceEnhancementAgent, "from_settings", forbidden)
    monkeypatch.setattr(pipeline.SpeakerAnalysisService, "from_settings", forbidden)
    pipeline_instance = ProfessionalPipeline(
        AdvancedEditingOptions(), configured(tmp_path), tmp_path
    )
    result, edl = result_fixture(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    prepared = pipeline_instance.prepare(Path(result["path"]), {}, edl, [])
    assert prepared.render_kwargs == {} and prepared.public_metadata == {}
    items, metadata = pipeline_instance.finish(
        result, prepared, clip_id=uuid4(), revision_id=uuid4()
    )
    assert items == [] and metadata == {}
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_quality_reads_output_srt_not_source_canonical_timestamps(monkeypatch, tmp_path):
    result, edl = result_fixture(tmp_path)
    captured = {}

    def inspect(self, path, **kwargs):
        captured.update(kwargs)
        return quality_report("WARNING")

    monkeypatch.setattr(pipeline.QualityAgent, "run", inspect)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(quality_review=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    items, metadata = instance.finish(
        result, prepared, clip_id=uuid4(), revision_id=uuid4(), expected_audio=True
    )
    assert captured["captions"] == [{"start_us": 100000, "end_us": 600000, "text": "Fala de teste"}]
    assert captured["expected_audio"] is True
    assert captured["expected_size"] == (1080, 1920)
    assert metadata["professional_quality"]["status"] == "WARNING"
    assert len(items) == 1 and items[0]["kind"] == "quality_report_1"
    assert "Fala de teste" not in Path(items[0]["path"]).read_text(encoding="utf-8")
    assert "path" not in json.dumps(metadata)


@pytest.mark.parametrize("size", [(1080, 1920), (1080, 1350), (1080, 1080), (1920, 1080)])
def test_quality_receives_configured_size_independently_of_output_metadata(monkeypatch, tmp_path, size):
    result, edl = result_fixture(tmp_path)
    # The requested canvas must not be inferred from an incorrectly encoded export.
    result["metadata"] = {"width": 720, "height": 1280}
    captured = {}

    def inspect(self, path, **kwargs):
        captured.update(kwargs)
        return quality_report("FAIL")

    monkeypatch.setattr(pipeline.QualityAgent, "run", inspect)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(quality_review=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    with pytest.raises(MediaError, match="revisão técnica"):
        instance.finish(result, prepared, clip_id=uuid4(), revision_id=uuid4(), expected_size=size)
    assert captured["expected_size"] == size
    assert not list(tmp_path.glob("quality_report-*.json"))


def test_quality_fail_prevents_any_artifact_publication_input(monkeypatch, tmp_path):
    result, edl = result_fixture(tmp_path)
    monkeypatch.setattr(pipeline.QualityAgent, "run", lambda *a, **k: quality_report("FAIL"))
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(quality_review=True, thumbnails=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    with pytest.raises(MediaError) as error:
        instance.finish(result, prepared, clip_id=uuid4(), revision_id=uuid4())
    assert error.value.code == "PROFESSIONAL_QUALITY_REJECTED"
    assert not list(tmp_path.glob("quality_report-*.json"))
    assert not list(tmp_path.glob("thumbs-*"))


def test_changed_edl_rejected_before_checks_or_registration(tmp_path):
    result, edl = result_fixture(tmp_path)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(quality_review=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    result["edit_decision_list"] = edit_decision_list(5_000_000, 6_000_000, None)
    with pytest.raises(MediaError) as error:
        instance.finish(result, prepared, clip_id=uuid4(), revision_id=uuid4())
    assert error.value.code == "ADVANCED_EDL_CHANGED"


def test_unavailable_color_does_not_pass_arbitrary_path_or_claim_applied(monkeypatch, tmp_path):
    result, edl = result_fixture(tmp_path)
    from backend.schemas.color import ColorProfile

    def unavailable(profile):
        raise pipeline.ColorUnavailable()

    monkeypatch.setattr(pipeline, "bake_color_cube", unavailable)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(color=ColorProfile().model_dump()), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    assert prepared.render_kwargs == {}
    assert prepared.public_metadata["color"]["applied"] is False
    assert not list(tmp_path.glob("color-*.cube"))


def test_color_is_whitelisted_owned_content_and_exact_edl_cache(monkeypatch, tmp_path):
    result, edl = result_fixture(tmp_path)
    from backend.schemas.color import ColorProfile

    content = b"LUT_3D_SIZE 2\n0 0 0\n"
    calls = []
    monkeypatch.setattr(
        pipeline, "bake_color_cube", lambda profile: calls.append(profile) or content
    )
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(color=ColorProfile(preset="warm").model_dump()),
        configured(tmp_path),
        tmp_path,
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    assert prepared.render_kwargs["color_lut"].read_bytes() == content
    assert prepared.public_metadata["color"]["lut_sha256"] == hashlib.sha256(content).hexdigest()
    assert instance.prepare(result["path"], {}, edl, []) is prepared
    assert len(calls) == 1
    changed = edit_decision_list(
        5_000_000, 7_000_000, [{"start_us": 5_000_000, "end_us": 6_000_000}]
    )
    assert instance.prepare(result["path"], {}, changed, []) is not prepared
    assert len(calls) == 2


def test_manual_gain_preserves_voice_and_no_audio_reports_no_stream(tmp_path):
    result, edl = result_fixture(tmp_path)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(voice_enhancement=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {"has_audio": True}, edl, [], manual_volume=0.5)
    assert prepared.render_kwargs == {}
    assert prepared.public_metadata["voice_enhancement"]["reason"] == "manual_audio_preserved"
    prepared = instance.prepare(result["path"], {"has_audio": False}, edl, [], manual_volume=1)
    assert prepared.public_metadata["voice_enhancement"]["reason"] == "no_audio_stream"


def test_missing_pyannote_weights_never_fabricates_turns_or_matches_faces(tmp_path):
    result, edl = result_fixture(tmp_path)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(speaker_analysis=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {"has_audio": True}, edl, [])
    report = prepared.public_metadata["speaker_analysis"]
    assert not report["available"]
    assert report["warnings"] == ["PYANNOTE_LOCAL_WEIGHTS_REQUIRED"]
    assert report["face_voice_association_available"] is False
    assert "turns" not in report


def test_requested_advanced_video_is_explicitly_unavailable_not_applied(tmp_path):
    result, edl = result_fixture(tmp_path)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(interpolate=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(result["path"], {}, edl, [])
    assert prepared.public_metadata["advanced_video"]["status"] == "unavailable"
    assert prepared.public_metadata["advanced_video"]["artifacts"] == []


def test_cancellation_propagates_before_any_work(tmp_path):
    def cancel():
        raise MediaAbort("LEASE_LOST", "Cancelado.")

    instance = ProfessionalPipeline(
        AdvancedEditingOptions(), configured(tmp_path), tmp_path, check=cancel
    )
    with pytest.raises(MediaAbort):
        instance.prepare(tmp_path / "missing.mp4", {}, edit_decision_list(0, 1, None), [])


def test_successful_enhancement_consumes_prefilters_once_and_restores_private_kwargs(
    monkeypatch, tmp_path
):
    result, edl = result_fixture(tmp_path)
    captured = {}
    pcm = tmp_path / "prepared.wav"
    pcm.write_bytes(b"fake PCM explicitly")

    def prepare(source, destination, metadata, edl, **kwargs):
        captured.update(kwargs)
        return pcm

    monkeypatch.setattr(pipeline, "prepare_voice_pcm", prepare)
    monkeypatch.setattr(pipeline, "processing_filter", lambda *a, **k: "volume=2.000000dB")

    class FakeEnhancer:
        def enhance(self, source, destination, **kwargs):
            destination.write_bytes(b"fake enhanced PCM")
            return destination, SimpleNamespace(
                applied=True,
                model_dump=lambda **k: {
                    "applied": True,
                    "provider": "deepfilter_rust",
                    "reason": "applied",
                },
            )

    monkeypatch.setattr(
        pipeline.VoiceEnhancementAgent, "from_settings", lambda settings: FakeEnhancer()
    )
    original = {"edl_sha256": "fixture", "gain_db": 2}
    before = copy.deepcopy(original)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(voice_enhancement=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(
        result["path"],
        {"has_audio": True},
        edl,
        [{"start_us": 5_000_000, "end_us": 7_000_000, "text": "fictício"}],
        audio_processing=original,
    )
    assert prepared.render_kwargs["voice_override"].is_file()
    assert prepared.render_kwargs["audio_processing"] is None
    assert captured["voice_filter"] == "volume=2.000000dB"
    assert prepared.public_metadata["voice_enhancement"]["pre_enhancement_measurement"] == before
    assert original == before


def test_enhancement_fallback_retains_existing_audio_plan(monkeypatch, tmp_path):
    result, edl = result_fixture(tmp_path)
    captured = []

    def unavailable(*args, **kwargs):
        captured.append(kwargs["voice_filter"])
        raise MediaError("VOICE_PREPARATION_FAILED", "Simulated media failure")

    monkeypatch.setattr(pipeline, "prepare_voice_pcm", unavailable)
    monkeypatch.setattr(pipeline, "processing_filter", lambda *a, **k: "volume=1dB")
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(voice_enhancement=True), configured(tmp_path), tmp_path
    )
    prepared = instance.prepare(
        result["path"], {"has_audio": True}, edl, [], audio_processing={"fixture": True}
    )
    assert prepared.render_kwargs == {}
    assert prepared.voice_artifact is None
    assert captured == ["volume=1dB"]
    assert (
        prepared.public_metadata["voice_enhancement"]["reason"] == "voice_preparation_unavailable"
    )


def test_voice_artifact_has_scoped_identifier_and_public_url_only(tmp_path):
    from workers.advanced.pipeline import PreparedProfessional
    from workers.rendering.audio_processing import edl_digest

    result, edl = result_fixture(tmp_path)
    voice = tmp_path / "enhanced.wav"
    voice.write_bytes(b"explicit fake enhanced voice")
    report = {"applied": True, "provider": "deepfilter_rust"}
    prepared = PreparedProfessional(
        edl_digest(edl), {"voice_override": voice}, {"voice_enhancement": report}, voice
    )
    before = copy.deepcopy(prepared.public_metadata)
    instance = ProfessionalPipeline(
        AdvancedEditingOptions(voice_enhancement=True), configured(tmp_path), tmp_path
    )
    clip_id, revision_id = uuid4(), uuid4()
    items, metadata = instance.finish(
        result, prepared, clip_id=clip_id, revision_id=revision_id, clip_index=3
    )
    assert len(items) == 1 and items[0]["kind"] == "enhanced_voice_3"
    assert items[0]["metadata"]["clip_id"] == str(clip_id)
    assert items[0]["metadata"]["revision_id"] == str(revision_id)
    assert metadata["voice_enhancement"]["content_url"] == f"/v1/artifacts/{items[0]['id']}/content"
    assert str(tmp_path) not in json.dumps(metadata)
    assert prepared.public_metadata == before
