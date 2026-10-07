"""Decode pixels and audio from actual FFmpeg exports of synthetic media."""

import hashlib
import subprocess
from uuid import uuid4

import numpy as np
import pytest
import test_clips_real as real_media

from backend.schemas.editing import EditingOptions
from workers.ai_editor import DirectorAgent, ReviewerAgent, build_editing_context
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.sounds import LocalSoundLibrary
from workers.pacing.audio import AudioAnalyzer
from workers.rendering.clips import ClipRenderer
from workers.scoring.control import Budget

pytestmark = pytest.mark.real_media
runner = real_media.runner
_frame = real_media._frame


def library(root):
    import json
    import wave

    root.mkdir()
    path = root / "synthetic.wav"
    samples = (np.sin(np.arange(14400) * 2 * np.pi * 880 / 48000) * 20000).astype("<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "assets": [
                    {
                        "id": "soft_impact",
                        "file": path.name,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "license": "owned",
                        "author": "Synthetic test generator",
                        "origin": "Fictitious local test",
                        "authorization_declared": True,
                    }
                ],
            }
        )
    )
    return LocalSoundLibrary(root)


def _tone_energy(runner, path, start, frequency):
    raw = runner._run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(start),
            "-i",
            str(path),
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
        code="fixture_audio_failed",
        phase="verify",
    )
    samples = np.frombuffer(raw, dtype="<f4")
    assert len(samples) > 3000 and np.max(np.abs(samples)) < 0.99
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    frequencies = np.fft.rfftfreq(len(samples), 1 / 48000)
    return spectrum[np.abs(frequencies - frequency) < 20].max()


@pytest.mark.parametrize("audio", [True, False])
def test_actual_plan_pause_zoom_emphasis_transition_and_local_sound(runner, tmp_path, audio):
    source, pcm = tmp_path / "synthetic.mp4", tmp_path / "source.wav"
    command = [
        runner.ffmpeg_path,
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "color=white:size=320x180:rate=30:duration=9,drawbox=x=145:y=75:w=30:h=30:color=red:t=fill",
    ]
    if audio:
        command += [
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.1*sin(2*PI*440*t)*not(between(t\\,2\\,5)):s=48000:d=9",
            "-c:a",
            "aac",
        ]
    command += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)]
    assert subprocess.run(command, capture_output=True, shell=False, timeout=30).returncode == 0
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    measured = None
    if audio:
        result = subprocess.run(
            [
                runner.ffmpeg_path,
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-i",
                str(source),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(pcm),
            ],
            capture_output=True,
            shell=False,
            timeout=30,
        )
        assert result.returncode == 0
        measured = AudioAnalyzer().analyze(
            pcm, duration_us=9_000_000, budget=Budget.start(seconds=30)
        )
    transcript = {
        "status": "COMPLETED",
        "quality": {"word_timestamps": "complete"},
        "segments": [
            {
                "start_us": 0,
                "end_us": 1_000_000,
                "text": "fala",
                "words": [
                    {
                        "start_us": 0,
                        "end_us": 1_000_000,
                        "text": "fala",
                        "timestamp_source": "asr_word",
                    }
                ],
            },
            {
                "start_us": 5_000_000,
                "end_us": 7_000_000,
                "text": "SQL exemplo",
                "words": [
                    {
                        "start_us": 5_000_000,
                        "end_us": 5_800_000,
                        "text": "SQL",
                        "timestamp_source": "asr_word",
                    },
                    {
                        "start_us": 5_800_000,
                        "end_us": 7_000_000,
                        "text": "exemplo",
                        "timestamp_source": "asr_word",
                    },
                ],
            },
        ],
    }
    evidence = build_editing_context(
        transcript,
        {
            "scenes": [
                {"start_us": 0, "end_us": 8_000_000, "change_score": 0.0},
                {"start_us": 8_000_000, "end_us": 9_000_000, "change_score": 0.8},
            ]
        },
        video_id=uuid4(),
        source_duration_us=9_000_000,
        start_us=0,
        end_us=9_000_000,
        audio_result=measured,
    )
    options = EditingOptions(
        category="educational", remove_pauses=True, transitions=True, sound_effects=True
    )
    directed = DirectorAgent().direct(evidence, options)
    plan = directed.plan
    compiled = compile_edit(
        plan, evidence, options, library=library(tmp_path / "sfx"), tool_calls=directed.calls
    )
    assert (
        ReviewerAgent().review_compilation(plan, evidence, options, compiled).status == "approved"
    )
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "output.mp4",
        start_us=0,
        end_us=9_000_000,
        words=[w for s in transcript["segments"] for w in s["words"]],
        style="Bold",
        crop={"mode": "center"},
        keep_intervals=[
            {"start_us": s["source_start_us"], "end_us": s["source_end_us"]}
            for s in compiled.edl["intervals"]
        ],
        effects=compiled.effects,
        sounds=compiled.sounds,
    )
    assert result["metadata"]["audio_codec"] == "aac"
    assert ReviewerAgent().review_render(compiled, result, expected_audio=True).status == "approved"
    assert abs(result["duration_us"] - compiled.edl["output_duration_us"]) <= 70_000
    assert (compiled.edl["output_duration_us"] < 9_000_000) is audio
    emphasis = next(e for e in compiled.effects.items if e.type == "caption_emphasis")
    offset = (emphasis.start_us - 5_000_000) / 1e6
    before, zoomed, after = (
        _frame(runner, result["path"], t) for t in (0.5, 5.2 + offset, 7.5 + offset)
    )

    def red_pixels(frame):
        return ((frame[:, :, 0] > 160) & (frame[:, :, 1] < 70) & (frame[:, :, 2] < 70)).sum()

    assert red_pixels(zoomed) > red_pixels(before) * 1.15
    assert abs(red_pixels(after) - red_pixels(before)) < red_pixels(before) * 0.12

    def yellow_pixels(frame):
        lower = frame[340:460]
        return ((lower[:, :, 0] > 170) & (lower[:, :, 1] > 100) & (lower[:, :, 2] < 100)).sum()

    assert (
        yellow_pixels(zoomed) > 15
        and yellow_pixels(_frame(runner, result["path"], 6.3 + offset)) == 0
    )
    middle = 8 + offset
    assert _frame(runner, result["path"], middle)[:250].mean() < before[:250].mean() * 0.3
    assert _frame(runner, result["path"], middle + 0.3)[:250].mean() > before[:250].mean() * 0.9
    assert (
        _tone_energy(runner, result["path"], 5.06 + offset, 880)
        > _tone_energy(runner, result["path"], 0.4, 880) * 10 + 1
    )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum
