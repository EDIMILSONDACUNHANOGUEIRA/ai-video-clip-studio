"""Independent PCM evidence, safety limits and immutable legacy behavior."""

import hashlib
import wave
from contextlib import contextmanager
from uuid import UUID

import numpy as np
import pytest
from pydantic import ValidationError

from backend.schemas.audio_processing import AudioProcessingOptions, AudioProcessingPlan
from workers.ai_editor.specialized import AudioAgent
from workers.rendering.audio_processing import (
    RATE,
    analyze_pcm,
    plan_from_measurements,
    prepare_audio_processing,
    processing_filter,
)
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaAbort, MediaError


def fixture_edl():
    return edit_decision_list(0, 4_000_000, None)


def segments():
    return [
        {
            "start_us": 1_000_000,
            "end_us": 3_000_000,
            "words": [{"start_us": 1_000_000, "end_us": 3_000_000, "text": "fala"}],
        }
    ]


def pcm_fixture(path, *, speech_amplitude=0.05, noise_amplitude=0.005, tonal_noise=False):
    t = np.arange(RATE * 4) / RATE
    rng = np.random.default_rng(317)
    noise = (np.sin(t * np.pi * 240) if tonal_noise else rng.normal(size=len(t))) * noise_amplitude
    speech = np.sin(t * np.pi * 880) * speech_amplitude * ((t >= 1) & (t < 3))
    samples = np.column_stack((speech + noise, speech - noise))
    with wave.open(str(path), "wb") as out:
        out.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes((samples * 32767).astype("<i2").tobytes())


def measured():
    return dict(
        voice_rms=0.04,
        sample_peak=0.08,
        measured_voice_us=2_000_000,
        noise_rms=0.005,
        noise_flatness=0.55,
        measured_noise_us=750_000,
        noise_stationary=True,
    )


def test_opt_out_never_reads_source_and_filter_is_identically_empty():
    plan = prepare_audio_processing(None, None, {}, {}, [], {}, runner=None, complete=False)
    assert plan is None and processing_filter(None, fixture_edl(), volume=1) == ""


@pytest.mark.parametrize("value", [1, "true", None])
def test_options_require_real_booleans(value):
    with pytest.raises(ValidationError):
        AudioProcessingOptions(normalize_audio=value)


def test_unknown_audio_control_is_rejected():
    with pytest.raises(ValidationError):
        AudioProcessingOptions(ffmpeg_filter="volume=10")


def test_independent_stereo_pcm_recovers_voice_and_noise_without_phase_cancellation(tmp_path):
    path = tmp_path / "original-procedural.wav"
    pcm_fixture(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = analyze_pcm(path, fixture_edl(), segments(), complete=True)
    assert result["voice_rms"] == pytest.approx(0.0357, abs=0.0002)
    assert result["noise_rms"] == pytest.approx(0.005, abs=0.0002)
    assert result["noise_flatness"] > 0.3 and result["noise_stationary"]
    assert result["measured_voice_us"] == 2_000_000
    assert result["measured_noise_us"] >= 500_000
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    plan = plan_from_measurements(
        {"normalize_audio": True, "reduce_noise": True}, fixture_edl(), result
    )
    assert plan.gain_db == 6 and plan.noise_reduction_db == 6
    assert "afftdn=nr=6:" in processing_filter(plan, fixture_edl(), volume=1)


def test_tonal_background_does_not_become_denoise_evidence(tmp_path):
    path = tmp_path / "tonal-background.wav"
    pcm_fixture(path, tonal_noise=True)
    result = analyze_pcm(path, fixture_edl(), segments(), complete=True)
    assert result["noise_flatness"] < 0.3
    plan = plan_from_measurements({"reduce_noise": True}, fixture_edl(), result)
    assert not plan.noise_removal_applied and plan.noise_reason == "noise_not_eligible"


def test_codec_style_lowpass_does_not_hide_broadband_noise_in_the_voice_band(tmp_path):
    path = tmp_path / "band-limited-noise.wav"
    pcm_fixture(path, noise_amplitude=0.008)
    with wave.open(str(path), "rb") as source:
        samples = (
            np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
            .astype(np.float64)
            .reshape(-1, 2)
        )
    spectrum = np.fft.rfft(samples, axis=0)
    spectrum[np.fft.rfftfreq(len(samples), 1 / RATE) > 10_000] = 0
    filtered = np.fft.irfft(spectrum, n=len(samples), axis=0)
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(filtered).astype("<i2").tobytes())
    result = analyze_pcm(path, fixture_edl(), segments(), complete=True)
    assert result["noise_flatness"] > 0.3
    plan = plan_from_measurements({"reduce_noise": True}, fixture_edl(), result)
    assert plan.noise_removal_applied


def test_missing_alignment_never_treats_quiet_speech_as_noise(tmp_path):
    assert (
        analyze_pcm(
            tmp_path / "does-not-need-to-exist.wav", fixture_edl(), segments(), complete=False
        )
        is None
    )
    unaligned = [{"start_us": 1_000_000, "end_us": 3_000_000, "words": []}]
    assert (
        analyze_pcm(
            tmp_path / "does-not-need-to-exist.wav", fixture_edl(), unaligned, complete=True
        )
        is None
    )


def test_no_contiguous_half_second_gap_prevents_noise_measurement(tmp_path):
    path = tmp_path / "continuous.wav"
    pcm_fixture(path)
    continuous = [
        {"start_us": 0, "end_us": 4_000_000, "words": [{"start_us": 0, "end_us": 4_000_000}]}
    ]
    result = analyze_pcm(path, fixture_edl(), continuous, complete=True)
    assert result["noise_rms"] is None and result["measured_noise_us"] == 0


@pytest.mark.parametrize(
    "volume,reason",
    [(0, "muted"), (0.5, "manual_volume_preserved"), (2, "manual_volume_preserved")],
)
def test_normalization_does_not_unmute_or_override_manual_gain(volume, reason):
    plan = plan_from_measurements(
        {"normalize_audio": True}, fixture_edl(), measured(), volume=volume
    )
    assert plan.gain_db == 0 and plan.normalization_reason == reason


def test_peak_headroom_overrules_the_loudness_target():
    evidence = measured() | {"sample_peak": 0.96}
    plan = plan_from_measurements({"normalize_audio": True}, fixture_edl(), evidence)
    assert plan.normalization_reason == "peak_limited" and plan.gain_db < 0
    assert evidence["sample_peak"] * 10 ** (plan.gain_db / 20) <= 0.880001


@pytest.mark.parametrize(
    "key,value",
    [
        ("noise_stationary", False),
        ("noise_rms", 0.1),
        ("noise_flatness", 0.2),
        ("voice_rms", 0.008),
    ],
)
def test_ineligible_noise_is_omitted(key, value):
    plan = plan_from_measurements({"reduce_noise": True}, fixture_edl(), measured() | {key: value})
    assert plan.noise_reduction_db == 0 and plan.noise_floor_dbfs is None


def test_audio_plan_is_bound_to_edl_and_manual_volume():
    plan = plan_from_measurements({"normalize_audio": True}, fixture_edl(), measured())
    with pytest.raises(ValueError):
        processing_filter(plan, edit_decision_list(0, 3_000_000, None), volume=1)
    with pytest.raises(ValueError):
        processing_filter(plan, fixture_edl(), volume=0.5)


def test_forged_constructed_plan_and_nonfinite_metrics_are_revalidated():
    plan = plan_from_measurements({"normalize_audio": True}, fixture_edl(), measured())
    forged = plan.model_copy(update={"gain_db": 30})
    with pytest.raises(ValidationError):
        processing_filter(forged, fixture_edl(), volume=1)
    with pytest.raises(ValidationError):
        AudioProcessingPlan.model_validate(plan.model_dump() | {"voice_rms": float("nan")})


def test_wrong_pcm_format_or_duration_is_rejected(tmp_path):
    path = tmp_path / "wrong.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes(b"\x00\x00" * RATE)
    with pytest.raises(ValueError):
        analyze_pcm(path, fixture_edl(), segments(), complete=True)


def test_unaligned_speech_outside_the_clip_does_not_block_this_clip(tmp_path):
    path = tmp_path / "owned.wav"
    pcm_fixture(path)
    unrelated = {"start_us": 8_000_000, "end_us": 9_000_000, "words": []}
    result = analyze_pcm(path, fixture_edl(), segments() + [unrelated], complete=True)
    assert result["measured_voice_us"] == 2_000_000


def test_pcm_analysis_propagates_the_global_cancel_signal(tmp_path):
    path = tmp_path / "owned.wav"
    pcm_fixture(path)
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise MediaAbort("LEASE_LOST", "Execução interrompida.")

    with pytest.raises(MediaAbort):
        analyze_pcm(path, fixture_edl(), segments(), complete=True, check=check)
    assert calls == 3


def test_global_deadline_after_optional_decode_failure_is_never_hidden(tmp_path):
    source = tmp_path / "owned.wav"
    pcm_fixture(source)

    class FailedRunner:
        ffmpeg_path = "never-launched"

        @contextmanager
        def total_budget(self):
            yield

        def _run(self, *args, **kwargs):
            raise MediaError("media_timeout", "Orçamento local esgotado.")

    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise MediaAbort("JOB_TIMEOUT", "Prazo global esgotado.")

    with pytest.raises(MediaAbort):
        prepare_audio_processing(
            source,
            tmp_path,
            {
                "has_audio": True,
                "canonical_origin_us": 0,
                "format_start_us": 0,
                "audio_stream_index": 0,
            },
            fixture_edl(),
            segments(),
            {"normalize_audio": True},
            runner=FailedRunner(),
            complete=True,
            check=check,
        )


@pytest.mark.parametrize(
    "quality,expected",
    [
        ({"word_timestamps": "complete"}, True),
        ({"word_timestamps": "partial"}, False),
        ({"word_timestamps": "complete", "segment_text_may_include_clipped_audio": True}, False),
    ],
)
def test_manual_plan_replay_derives_alignment_from_canonical_source(quality, expected):
    transcript = {
        "status": "COMPLETED",
        "quality": quality,
        "segments": [segments()[0] | {"text": "Fala fictícia"}],
    }
    assert (
        AudioAgent.alignment_complete(
            transcript, fixture_edl(), video_id=UUID(int=1), source_duration_us=4_000_000
        )
        is expected
    )


@pytest.mark.parametrize("key,value", [("filter", "volume=999"), ("path", "secret.wav")])
def test_processing_plan_never_accepts_client_filters_or_paths(key, value):
    plan = plan_from_measurements({"normalize_audio": True}, fixture_edl(), measured())
    with pytest.raises(ValidationError):
        AudioProcessingPlan.model_validate(plan.model_dump() | {key: value})


def test_agent_report_separates_requested_options_from_applied_processing():
    old_report = {"normalization_applied": False, "noise_removal_applied": False}
    assert AudioAgent.processing_report(old_report, None) is old_report
    omitted = plan_from_measurements({"normalize_audio": True}, fixture_edl(), None)
    report = AudioAgent.processing_report(old_report, omitted)
    assert report["processing"]["options"]["normalize_audio"] is True
    assert report["normalization_applied"] is False
    applied = plan_from_measurements({"normalize_audio": True}, fixture_edl(), measured())
    report = AudioAgent.processing_report(old_report, applied)
    assert report["normalization_applied"] is True and report["noise_removal_applied"] is False
    assert old_report == {"normalization_applied": False, "noise_removal_applied": False}
