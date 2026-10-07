"""Real OpenCV decoding over locally generated public-safe synthetic video."""

import shutil
import subprocess
import wave

import numpy as np
import pytest

from workers.scene_detection import SceneDetector
from workers.scoring.control import AnalysisError
from workers.scoring.pipeline import analyze

pytestmark = pytest.mark.real_media
SECOND = 1_000_000


@pytest.fixture
def known_scene(tmp_path, media_paths):
    ffmpeg, _ = media_paths
    if not shutil.which(ffmpeg):
        pytest.skip("FFmpeg local não configurado")
    video = tmp_path / "known-scenes.mp4"
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x90:r=10:d=20",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x90:r=10:d=20",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, "Falha na criação de fixture sintética local"
    audio = tmp_path / "known-audio.wav"
    samples = (0.1 * np.sin(2 * np.pi * 440 * np.arange(40 * 16000) / 16000) * 32768).astype("<i2")
    samples[18 * 16000 : 19 * 16000] = 0
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(samples.tobytes())
    segments = [
        {
            "start_us": start * SECOND,
            "end_us": (start + 5) * SECOND,
            "text": "How can we explain this fictitious example?",
            "words": [
                {
                    "start_us": word * SECOND,
                    "end_us": (word + 1) * SECOND,
                    "text": "example." if word % 5 == 4 else "example",
                }
                for word in range(start, start + 5)
            ],
        }
        for start in range(0, 40, 5)
    ]
    return (
        video,
        audio,
        {
            "timeline": {"source_origin_us": 0, "source_duration_us": 40 * SECOND},
            "segments": segments,
        },
    )


def test_known_scene_transition_timing_and_bounded_samples(known_scene):
    video, _, _ = known_scene
    measured = SceneDetector().detect(video, duration_us=40 * SECOND)
    assert len(measured["scenes"]) == 2
    assert abs(measured["scenes"][1]["start_us"] - 20 * SECOND) <= SECOND // 2
    assert measured["scenes"][1]["change_score"] >= 0.4
    assert measured["scenes"][0]["start_us"] == 0
    assert measured["scenes"][-1]["end_us"] == 40 * SECOND
    assert measured["decoded_frames"] == 400
    assert measured["sample_count"] == 80


def test_full_local_analysis_preserves_media_and_selects_valid_clips(known_scene):
    video, audio, source = known_scene
    original = video.read_bytes(), audio.read_bytes()
    progress = []
    result = analyze(
        video,
        audio,
        source,
        duration_us=40 * SECOND,
        preset="15_30",
        max_clips=2,
        progress=lambda stage, percent: progress.append((stage, percent)),
    )
    assert result["outcome"] == "selected"
    assert result["analysis_version"] == "local-analysis-v1"
    assert result["candidates"]
    selected = [item for item in result["candidates"] if item["selected"]]
    assert 1 <= len(selected) <= 2
    assert all(
        15 * SECOND <= item["end_us"] - item["start_us"] <= 30 * SECOND
        for item in result["candidates"]
    )
    assert all(
        item["coverage"] == 1 and item["metrics"]["semantic"] is None
        for item in result["candidates"]
    )
    assert all(0 <= item["score"] <= 100 for item in selected)
    assert result["pacing"]["suggestions"]
    assert all(not item["automatic_removal"] for item in result["pacing"]["suggestions"])
    assert progress == [
        ("SCENES", 0),
        ("AUDIO", 30),
        ("SEGMENTING", 50),
        ("SCORING", 65),
        ("SELECTING", 85),
        ("ANALYSIS_READY", 99),
    ]
    assert (video.read_bytes(), audio.read_bytes()) == original
    assert (
        analyze(video, audio, source, duration_us=40 * SECOND, preset="15_30", max_clips=2)
        == result
    )


def test_short_media_has_explicit_no_candidate_outcome(known_scene):
    video, _, _ = known_scene
    result = analyze(video, None, {"segments": []}, duration_us=14 * SECOND)
    assert result["outcome"] == "no_eligible_candidates"
    assert result["candidates"] == []
    assert not result["audio_analysis"]["available"]
    assert result["scenes"][-1]["end_us"] == 14 * SECOND


@pytest.mark.parametrize("kwargs", [{"max_decoded_frames": 100}, {"max_samples": 5}])
def test_real_decoding_honors_frame_and_sample_caps(known_scene, kwargs):
    video, _, _ = known_scene
    with pytest.raises(AnalysisError) as error:
        SceneDetector(**kwargs).detect(video, duration_us=40 * SECOND)
    assert error.value.code == "VIDEO_ANALYSIS_LIMIT"
