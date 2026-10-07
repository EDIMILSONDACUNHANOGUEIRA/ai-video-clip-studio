"""Decode real normalized media and verify visual replacement keeps original audio."""

import hashlib
import subprocess
from uuid import uuid4

import cv2
import numpy as np
import pytest
import test_clips_real as real_media
from test_ai_edit_real import _tone_energy

from workers.assets.editing import VisualCue
from workers.assets.media import normalize_asset
from workers.rendering.clips import ClipRenderer

pytestmark = pytest.mark.real_media
runner = real_media.runner


def provenance(kind):
    return {
        "id": "17",
        "kind": kind,
        "topic": "nature",
        "provider": "pexels",
        "author": "Synthetic fixture",
        "origin": "https://www.pexels.com/",
        "license": "Pexels fixture only",
        "license_url": "https://www.pexels.com/license/",
        "attribution": "Synthetic fixture; no downloaded content",
    }


@pytest.mark.parametrize("kind", ["video", "image", "sound"])
def test_real_normalization_has_bounded_decodable_outputs(runner, tmp_path, settings, kind):
    settings.ffmpeg_path, settings.ffprobe_path = runner.ffmpeg_path, runner.ffprobe_path
    if kind == "image":
        _, png = cv2.imencode(".png", np.full((180, 320, 3), (0, 0, 240), dtype=np.uint8))
        content = png.tobytes()
    else:
        source = tmp_path / ("fixture.mp3" if kind == "sound" else "fixture.mp4")
        args = [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=0.5"
            if kind == "sound"
            else "color=red:size=320x180:duration=4:rate=30",
        ]
        if kind == "video":
            args += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
        args += [str(source)]
        assert subprocess.run(args, capture_output=True, timeout=30).returncode == 0
        content = source.read_bytes()
    destination = tmp_path / "normalize"
    destination.mkdir()
    path, metadata = normalize_asset(content, provenance(kind), destination, settings)
    assert metadata["source_sha256"] == hashlib.sha256(content).hexdigest()
    assert metadata["authorization_declared"] and metadata["duration_us"] <= 4_035_000
    assert path.exists()


def test_visual_overlay_preserves_source_audio_duration_and_old_files(runner, tmp_path):
    source, visual, output = (
        tmp_path / "source.mp4",
        tmp_path / "visual.mp4",
        tmp_path / "output.mp4",
    )
    args = [
        runner.ffmpeg_path,
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "color=white:size=320x180:duration=8:rate=30",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=8:sample_rate=48000",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(source),
    ]
    assert subprocess.run(args, capture_output=True, timeout=30).returncode == 0
    assert (
        subprocess.run(
            [
                runner.ffmpeg_path,
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-f",
                "lavfi",
                "-i",
                "color=red:size=1080x1920:duration=4:rate=30",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-an",
                str(visual),
            ],
            capture_output=True,
            timeout=30,
        ).returncode
        == 0
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    cue = VisualCue(
        visual,
        hashlib.sha256(visual.read_bytes()).hexdigest(),
        2_000_000,
        4_000_000,
        {"artifact_id": str(uuid4()), "author": "Synthetic test"},
    )
    result = ClipRenderer(runner).render_clip(
        source,
        output,
        start_us=0,
        end_us=8_000_000,
        crop={"mode": "fit"},
        words=[],
        segments=[],
        visuals=(cue,),
        timeout=60,
    )
    assert result["output_duration_us"] == 8_000_000 and result["metadata"]["has_audio"]
    before_frame = real_media._frame(runner, output, 1)
    during = real_media._frame(runner, output, 3)
    after = real_media._frame(runner, output, 5)
    # Center pixels are red only during the explicit visual placement.
    center = (during.shape[0] // 2, during.shape[1] // 2)
    assert during[center][0] > 200 and during[center][1] < 20
    assert before_frame[center].min() > 220 and after[center].min() > 220
    assert _tone_energy(runner, output, 3, 440) > _tone_energy(runner, output, 3, 880) * 20
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
