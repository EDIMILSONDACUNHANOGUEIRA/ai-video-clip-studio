"""Actual FFmpeg pixels, PCM, dimensions, replay duration and opt-in compatibility."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_clips_real as real

from backend.schemas.moments import MomentEditingOptions, MomentTimeline
from workers.ai_editor.moment_direction import compile_moment_timeline
from workers.ai_editor.moments import MomentDetector
from workers.pacing.audio import AudioAnalyzer
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list

pytestmark = pytest.mark.real_media
runner = real.runner


def timeline(name, *, duration=3_000_000):
    values = {
        "name": name,
        "start_us": 700_000,
        "end_us": 1_000_000,
        "evidence": ["synthetic_measured_fixture"],
    }
    if name in {"hook", "cta", "keyword", "freeze_text"}:
        values["text"] = "Momento importante"
    if name == "reaction":
        values["reaction"] = "smile"
    if name in {"progress", "waveform"}:
        values.update(start_us=0, end_us=duration)
    return MomentTimeline(duration_us=duration, items=[values]).model_dump(mode="json")


@pytest.mark.parametrize(
    "name",
    [
        "punch_in",
        "shake",
        "flash",
        "whip",
        "glitch",
        "flash_transition",
        "freeze_text",
        "speed_ramp",
        "slow_replay",
        "hook",
        "progress",
        "cta",
        "keyword",
        "reaction",
        "profanity_beep",
        "waveform",
        "loop",
    ],
)
def test_closed_catalog_encodes_real_audio_video(name, runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / (name + ".mp4"),
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        output_format="16:9",
        preview_width=360,
        moment_timeline=timeline(name),
        segments=[{"start_us": 500_000, "end_us": 1_200_000, "text": "Fala existente"}],
    )
    assert result["metadata"]["has_audio"] and (result["width"], result["height"]) == (360, 202)
    expected = 3_600_000 if name == "slow_replay" else 3_300_000 if name == "loop" else 3_000_000
    assert abs(result["output_duration_us"] - expected) < 2
    assert abs(result["metadata"]["duration_us"] - expected) < 70_000
    assert result["moment_editing"]["applied"][0]["name"] == name
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    if name == "profanity_beep":
        import numpy as np

        output = runner._run(
            [
                runner.ffmpeg_path,
                "-hide_banner",
                "-v",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                result["path"],
                "-ss",
                "0.8",
                "-t",
                "0.1",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "48000",
                "-f",
                "f32le",
                "pipe:1",
            ],
            code="test_pcm",
            phase="verify",
        )
        samples = np.frombuffer(output, dtype="<f4")
        frequency = np.fft.rfftfreq(len(samples), 1 / 48000)[np.argmax(abs(np.fft.rfft(samples)))]
        assert abs(frequency - 1000) < 30


def test_absent_and_explicit_disabled_preserve_default_bytes_and_free_watermark_changes_pixels(
    runner, tmp_path
):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    render = ClipRenderer(runner)
    before = render.render_clip(
        source, tmp_path / "before.mp4", start_us=0, end_us=3_000_000, crop={"mode": "fit"}
    )
    disabled = render.render_clip(
        source,
        tmp_path / "disabled.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        moment_timeline=None,
        commercial_watermark=False,
    )
    assert (
        hashlib.sha256(open(before["path"], "rb").read()).hexdigest()
        == hashlib.sha256(open(disabled["path"], "rb").read()).hexdigest()
    )
    marked = render.render_clip(
        source,
        tmp_path / "free.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        commercial_watermark=True,
    )
    assert marked["commercial_watermark"]
    assert (
        real._frame(runner, tmp_path / "before.mp4", 1.2)
        != real._frame(runner, tmp_path / "free.mp4", 1.2)
    ).any()


@pytest.mark.parametrize("mode", ["webcam_split", "people_stacked"])
def test_layout_real_preserves_canvas_and_gameplay_full_frame(mode, runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    regions = [{"x": 0.0, "y": 0.1, "width": 0.35, "height": 0.8}]
    if mode == "people_stacked":
        regions.append({"x": 0.65, "y": 0.1, "width": 0.35, "height": 0.8})
    layout = {
        "mode": mode,
        "regions": regions,
        "confidence": 0.6,
        "provider": "face_rectangle_heuristic"
        if mode == "webcam_split"
        else "anonymous_face_samples",
    }
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "layout.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        moment_layout=layout,
        preview_width=360,
    )
    assert result["crop_track"]["mode"] == mode and result["metadata"]["has_audio"]
    assert (result["width"], result["height"]) == (360, 640)


@pytest.mark.parametrize("category", ["gameplay", "podcast", "vlog"])
def test_measured_category_pipeline_renders_caption_pixels_and_aligned_beep(
    category, runner, tmp_path
):
    """Fictional transcript is explicit; actual media supplies PCM and decoded pixels."""
    import numpy as np

    base = real._fixture(runner, tmp_path / "base.mp4", moving=True, audio=True)
    source = tmp_path / "source.mp4"
    runner._run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(base),
            "-c:v",
            "copy",
            "-af",
            "volume='if(between(t,0.7,1.1),5,0.5)':eval=frame",
            "-c:a",
            "aac",
            str(source),
        ],
        code="AUDIO_PATTERN_FAILED",
        phase="fixture",
    )
    audio_path = tmp_path / "measured.wav"
    runner.audio(source, audio_path)
    transcript = {
        "segments": [
            {
                "start_us": 700_000,
                "end_us": 1_300_000,
                "text": "Consegui! Momento importante hahaha",
                "words": [
                    {
                        "start_us": 800_000,
                        "end_us": 1_000_000,
                        "text": "porra",
                        "timestamp_source": "asr_word",
                    }
                ],
            }
        ]
    }
    measured = AudioAnalyzer().analyze(audio_path, duration_us=3_000_000)
    analysis = MomentDetector().analyze(
        duration_us=3_000_000, transcript=transcript, audio=measured
    )
    assert any(item.type == "audio_peak" and item.provider == "measured" for item in analysis.items)
    options = MomentEditingOptions(
        punch_in=True,
        shake=category == "gameplay",
        flash=category == "gameplay",
        hook=True,
        progress=True,
        keywords=True,
        reactions=category == "vlog",
        waveform=category == "podcast",
        profanity_beep=True,
    )
    moment_plan = compile_moment_timeline(
        analysis,
        options,
        edl=edit_decision_list(0, 3_000_000, [{"start_us": 0, "end_us": 3_000_000}]),
        transcript=transcript,
        category=category,
    )
    rendered = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "category.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        preview_width=360,
        moment_timeline=moment_plan.model_dump(mode="json"),
        segments=transcript["segments"],
    )
    baseline = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "baseline.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        preview_width=360,
        segments=transcript["segments"],
    )
    applied = {item["name"] for item in rendered["moment_editing"]["applied"]}
    assert {"punch_in", "hook", "progress", "keyword", "profanity_beep"} <= applied
    assert (
        {"shake", "flash"}
        if category == "gameplay"
        else {"waveform"}
        if category == "podcast"
        else {"reaction"}
    ) <= applied
    actual, original = (
        real._frame(runner, path, 0.9) for path in (rendered["path"], baseline["path"])
    )
    assert (
        np.count_nonzero(np.max(abs(actual.astype(int) - original.astype(int)), axis=2) > 40) > 200
    )
    assert np.count_nonzero(np.min(actual[20:70], axis=2) > 170) > 50
    assert "Consegui!" in Path(rendered["caption_paths"]["srt"]).read_text(encoding="utf-8")
    for instant, expected in ((0.85, 1000), (1.5, 440)):
        pcm = runner._run(
            [
                runner.ffmpeg_path,
                "-hide_banner",
                "-v",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                rendered["path"],
                "-ss",
                str(instant),
                "-t",
                "0.08",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "48000",
                "-f",
                "f32le",
                "pipe:1",
            ],
            code="PCM_FAILED",
            phase="verify",
        )
        samples = np.frombuffer(pcm, dtype="<f4")
        frequency = np.fft.rfftfreq(len(samples), 1 / 48000)[np.argmax(abs(np.fft.rfft(samples)))]
        assert abs(frequency - expected) < 30


def test_requested_rife_fallback_preserves_replay_without_download(runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    plan = timeline("slow_replay")
    plan["interpolation_requested"] = True
    result = ClipRenderer(runner, moment_settings=SimpleNamespace(rife_enabled=False)).render_clip(
        source,
        tmp_path / "replay.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        output_format="16:9",
        preview_width=360,
        moment_timeline=plan,
    )
    assert result["output_duration_us"] == 3_600_000 and result["metadata"]["has_audio"]
    assert result["moment_editing"]["interpolation"] == {
        "requested": True,
        "applied": False,
        "provider": "rife_ncnn_cpu",
        "code": "EXISTING_RIFE_DISABLED",
    }


def test_rife_sequence_is_wired_into_exact_replay_graph_using_fictional_midpoint_provider(
    runner, tmp_path, monkeypatch
):
    """Graph wiring is real FFmpeg; this fixture explicitly does not attest RIFE weights."""
    from PIL import Image

    from workers.advanced.interpolation import RifeInterpolation

    monkeypatch.setattr(RifeInterpolation, "readiness", lambda self: "ready")

    def fictional_midpoint(self, first, second, destination, **kwargs):
        with Image.open(first) as source_frame:
            Image.new("RGB", source_frame.size, "lime").save(destination)
        return destination, {"applied": True, "fixture": "fictional"}

    monkeypatch.setattr(RifeInterpolation, "midpoint", fictional_midpoint)
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    plan = timeline("slow_replay")
    plan["interpolation_requested"] = True
    result = ClipRenderer(
        runner, moment_settings=SimpleNamespace(advanced_video_timeout_seconds=10)
    ).render_clip(
        source,
        tmp_path / "rife-wiring.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        output_format="16:9",
        preview_width=360,
        moment_timeline=plan,
    )
    report = result["moment_editing"]["interpolation"]
    assert report["applied"] and report["interpolated_midpoints"] > 0
    assert result["output_duration_us"] == 3_600_000 and result["metadata"]["has_audio"]
    frames = [real._frame(runner, result["path"], instant) for instant in (1.02, 1.08, 1.14)]
    assert max((frame[:, :, 1] > 180).mean() for frame in frames) > 0.5
