import hashlib
import struct

import pytest
from pydantic import ValidationError

from backend.schemas.advanced_quality import (
    ProfessionalQualityReport,
    QualityCheck,
    ThumbnailCandidate,
    ThumbnailReport,
)
from workers.advanced import quality
from workers.advanced.quality import (
    ProfessionalQualityGate,
    caption_measurements,
    frame_metrics,
    sample_times,
)
from workers.advanced.thumbnails import ThumbnailAgent, ranking_score
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError


def test_frame_metrics_and_ranking_are_explicit_heuristics():
    dark = frame_metrics(bytes(128 * 128))
    mid = frame_metrics(bytes([128]) * (128 * 128))
    assert dark["near_black_pixel_fraction"] == 1
    assert mid["mean_luma"] == pytest.approx(128 / 255)
    assert dark["contrast"] == 0
    assert ranking_score(dark) == 0
    assert ranking_score(mid) > ranking_score(dark)
    with pytest.raises(ValueError):
        frame_metrics(b"small")


def test_context_output_times_get_priority_and_samples_are_bounded():
    result = sample_times(10_000_000, context_times_us=(2_000_000, 3_000_000))
    assert len(result) == 8
    assert result == sorted(result)
    assert {2_000_000, 3_000_000} <= set(result)
    assert all(0 <= t < 10_000_000 for t in result)
    assert sample_times(1) == [0]


@pytest.mark.parametrize("duration", [0, -1, True, 2.0, 14_400_000_001])
def test_sample_times_rejects_invalid_duration(duration):
    with pytest.raises(ValueError):
        sample_times(duration)


def test_caption_reading_flags_dont_expose_text_or_modify_cues():
    cues = [
        {"start_us": 0, "end_us": 100_000, "text": "Fala fictícia rápida"},
        {"start_us": 1_000_000, "end_us": 2_000_001, "text": "fora do vídeo"},
    ]
    measured, anchor = caption_measurements(cues, 2_000_000, {"x": 0.01})
    assert measured["fast_caption_cues"] == 1
    assert measured["short_caption_cues"] == 1
    assert measured["out_of_bounds_caption_cues"] == 1
    assert "text" not in str(measured)
    assert cues[0]["text"] == "Fala fictícia rápida"
    assert anchor is True


@pytest.mark.parametrize(
    "cues",
    [
        [{}],
        [{"start_us": True, "end_us": 1, "text": "x"}],
        ["invalid"],
        [dict(start_us=0, end_us=1, text="x" * 2001)],
    ],
)
def test_caption_measurements_reject_unbounded_or_invalid_data(cues):
    with pytest.raises(ValueError):
        caption_measurements(cues, 2_000_000)


def metadata(audio=True):
    return {
        "duration_us": 2_000_000,
        "width": 1080,
        "height": 1920,
        "has_audio": audio,
        "video_stream_index": 0,
        "audio_stream_index": 1 if audio else None,
        "canonical_origin_us": 0,
        "format_start_us": 0,
        "sample_aspect_ratio": "1:1",
        "rotation_degrees": 0,
    }


def fake_gate(monkeypatch, tmp_path, *, audio=True, dark=False, clipped=False):
    path = tmp_path / "export.mp4"
    path.write_bytes(b"fictitious immutable authorized export")
    runner = FFmpegRunner(timeout_seconds=10)
    monkeypatch.setattr(quality.MediaProbe, "inspect", lambda *a, **k: metadata(audio))
    monkeypatch.setattr(runner, "decode", lambda *a, **k: None)
    gray = bytes([0 if dark else 128]) * (128 * 128)
    pcm = struct.pack("<h", 32767 if clipped else 2000) * 16000
    monkeypatch.setattr(runner, "_run", lambda args, **k: pcm if "s16le" in args else gray)
    return ProfessionalQualityGate(runner), path


def test_quality_clean_export_passes_and_public_report_has_no_path(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    report = gate.run(path, expected_duration_us=2_000_000, expected_audio=True)
    assert report.status == "PASS"
    assert report.decoded
    assert report.inspected_sha256 == before
    assert report.measurements.sampled_frames == 8
    assert report.measurements.pcm_sample_count == 16000
    assert report.automatic_changes is False
    assert str(path) not in report.model_dump_json()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_dark_clip_clipping_and_fast_captions_are_advisory(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path, dark=True, clipped=True)
    report = gate.run(path, captions=[{"start_us": 0, "end_us": 100000, "text": "Fala fictícia"}])
    assert report.status == "WARNING"
    assert report.measurements.near_black_samples == 8
    assert report.measurements.saturated_sample_fraction == 1
    assert len(report.recommendations) == 3
    assert not any(c.status == "FAIL" for c in report.checks)


@pytest.mark.parametrize(
    "options",
    [
        {"expected_size": (1920, 1080)},
        {"expected_audio": False},
        {"expected_duration_us": 4_000_000},
    ],
)
def test_technical_expectation_mismatch_fails(monkeypatch, tmp_path, options):
    gate, path = fake_gate(monkeypatch, tmp_path)
    assert gate.run(path, **options).status == "FAIL"


def test_wrong_authorized_checksum_fails_before_probe(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path)
    assert gate.run(path, expected_sha256="f" * 64).status == "FAIL"


def test_expected_display_geometry_fails_for_residual_rotation(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        quality.MediaProbe, "inspect", lambda *a, **k: {**metadata(), "rotation_degrees": 90}
    )
    assert gate.run(path).status == "FAIL"
    assert gate.run(path, expected_size=None).status == "WARNING"


def test_decode_error_is_sanitized(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path)

    def invalid(*args, **kwargs):
        raise MediaError("private", f"private path {path}")

    monkeypatch.setattr(gate.runner, "decode", invalid)
    report = gate.run(path)
    assert report.status == "FAIL"
    assert not report.decoded
    assert str(path) not in report.model_dump_json()


def test_cancellation_is_never_downgraded_to_warning(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path)

    def cancelled():
        raise MediaAbort("cancelled", "Cancelado.")

    with pytest.raises(MediaAbort):
        gate.run(path, check=cancelled)


def test_checksum_change_during_review_fails(monkeypatch, tmp_path):
    gate, path = fake_gate(monkeypatch, tmp_path, audio=False)
    values = iter(["a" * 64, "b" * 64])
    monkeypatch.setattr(quality, "media_sha256", lambda *a, **k: next(values))
    report = gate.run(path)
    assert report.status == "FAIL"
    assert any(c.code == "MEDIA_CHANGED_DURING_REVIEW" for c in report.checks)


def test_public_quality_schema_rejects_incoherent_status_or_paths():
    with pytest.raises(ValidationError):
        ProfessionalQualityReport(
            status="PASS", checks=[QualityCheck(code="DECODE", status="FAIL", message="Inválido.")]
        )
    with pytest.raises(ValidationError):
        ProfessionalQualityReport(
            status="PASS",
            checks=[QualityCheck(code="DECODE", status="PASS", message="Válido.")],
            path="private",
        )


def test_public_thumbnail_schema_requires_real_selected_candidates():
    candidate = ThumbnailCandidate(
        candidate_index=0,
        output_time_us=0,
        sha256="a" * 64,
        score=0.5,
        mean_luma=0.5,
        contrast=0.2,
        edge_difference=0.1,
        near_black_pixel_fraction=0.0,
        selected=True,
    )
    with pytest.raises(ValidationError):
        ThumbnailReport(
            source_sha256="a" * 64, candidates=[candidate], selected_candidate_indices=[]
        )


def test_thumbnail_refuses_wrong_checksum_before_creating_files(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"fictitious authorized data")
    destination = tmp_path / "thumbs"
    destination.mkdir()
    with pytest.raises(MediaError, match="autorizado"):
        ThumbnailAgent(FFmpegRunner()).generate(source, destination, expected_sha256="a" * 64)
    assert not list(destination.iterdir())
