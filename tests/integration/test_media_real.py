"""Real FFmpeg tests with generated fixtures, never personal media."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from workers.rendering.media import FFmpegRunner, MediaError, MediaPipeline, MediaProbe

pytestmark = pytest.mark.real_media


@pytest.fixture
def runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; os testes reais de mídia não foram executados.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=30)


def fixture_video(runner, destination, *, audio=True, audio_offset=0, size="320x180", sar=None):
    command = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={size}:rate=24:duration=1.5",
    ]
    if audio:
        command.extend(
            [
                "-itsoffset",
                str(audio_offset),
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=1.2",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:a",
                "aac",
            ]
        )
    else:
        command.extend(["-an"])
    if sar is not None:
        command.extend(["-vf", f"setsar={sar}"])
    command.extend(
        ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination)]
    )
    subprocess.run(command, shell=False, check=True, capture_output=True, timeout=30)
    return destination


def test_real_preparation_validates_streams_durations_and_decode(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "synthetic.mp4")
    checksum_before = hashlib.sha256(source.read_bytes()).hexdigest()
    events = []
    result = MediaPipeline(runner).prepare(source, tmp_path / "attempt", events.append)
    artifacts = {item["kind"]: item for item in result["artifacts"]}
    assert set(artifacts) == {"audio", "proxy"}
    assert artifacts["audio"]["metadata"]["sample_rate"] == 16000
    assert artifacts["audio"]["metadata"]["channels"] == 1
    assert artifacts["audio"]["metadata"]["codec"] == "pcm_s16le"
    assert 1_000_000 < artifacts["audio"]["metadata"]["duration_us"] < 1_500_000
    proxy_metadata = artifacts["proxy"]["metadata"]
    assert proxy_metadata["video_codec"] == "h264" and proxy_metadata["audio_codec"] == "aac"
    assert proxy_metadata["width"] == 320 and proxy_metadata["height"] == 180
    assert abs(proxy_metadata["duration_us"] - 1_500_000) <= 100_000
    for artifact in artifacts.values():
        runner.decode(Path(artifact["path"]))
    assert checksum_before == hashlib.sha256(source.read_bytes()).hexdigest()
    assert any(event.get("complete") for event in events)


def test_real_proxy_preserves_nonzero_audio_video_offset(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "offset.mp4", audio_offset=0.3)
    result = MediaPipeline(runner).prepare(source, tmp_path / "offset-attempt")
    source_offset = result["source_metadata"]["audio_origin_us"]
    proxy = next(item for item in result["artifacts"] if item["kind"] == "proxy")
    assert 200_000 <= source_offset <= 350_000
    assert abs(proxy["metadata"]["audio_origin_us"] - source_offset) <= 60_000
    audio = next(item for item in result["artifacts"] if item["kind"] == "audio")
    assert audio["metadata"]["source_origin_us"] == source_offset


def test_real_video_without_audio_produces_decodable_proxy_only(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "silent.mp4", audio=False)
    result = MediaPipeline(runner).prepare(source, tmp_path / "silent-attempt")
    assert result["source_metadata"]["has_audio"] is False
    assert len(result["artifacts"]) == 1
    proxy = result["artifacts"][0]
    assert proxy["metadata"]["has_audio"] is False
    assert not (tmp_path / "silent-attempt" / "audio.wav").exists()
    runner.decode(Path(proxy["path"]))


def test_real_portrait_proxy_caps_height_and_preserves_aspect(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "portrait.mp4", audio=False, size="360x720")
    result = MediaPipeline(runner).prepare(source, tmp_path / "portrait-attempt")
    proxy = result["artifacts"][0]["metadata"]
    assert (proxy["width"], proxy["height"]) == (320, 640)
    assert proxy["sample_aspect_ratio"] == "1:1"


def test_real_anamorphic_source_is_normalized_without_distortion(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "anamorphic.mp4", audio=False, sar="2/1")
    result = MediaPipeline(runner).prepare(source, tmp_path / "anamorphic-attempt")
    proxy = result["artifacts"][0]["metadata"]
    assert (proxy["width"], proxy["height"]) == (640, 180)
    assert proxy["sample_aspect_ratio"] == "1:1"


def test_real_attached_cover_does_not_replace_moving_video(runner, tmp_path):
    cover, source = tmp_path / "cover.jpg", tmp_path / "with-cover.mp4"
    subprocess.run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "color=red:size=160x90",
            "-frames:v",
            "1",
            str(cover),
        ],
        shell=False,
        check=True,
        capture_output=True,
        timeout=30,
    )
    subprocess.run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-i",
            str(cover),
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=1.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.5",
            "-map",
            "0:v:0",
            "-map",
            "1:v:0",
            "-map",
            "2:a:0",
            "-c:v:0",
            "mjpeg",
            "-disposition:v:0",
            "attached_pic",
            "-c:v:1",
            "libx264",
            "-pix_fmt:v:1",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(source),
        ],
        shell=False,
        check=True,
        capture_output=True,
        timeout=30,
    )
    streams = runner.probe_json(source)["streams"]
    covers = {
        stream["index"]
        for stream in streams
        if (stream.get("disposition") or {}).get("attached_pic")
    }
    assert covers, "The synthetic fixture must actually contain an attached cover."
    result = MediaPipeline(runner).prepare(source, tmp_path / "cover-attempt")
    assert result["source_metadata"]["video_stream_index"] not in covers
    proxy = next(item for item in result["artifacts"] if item["kind"] == "proxy")
    assert (proxy["metadata"]["width"], proxy["metadata"]["height"]) == (320, 180)
    assert proxy["metadata"]["video_codec"] == "h264"
    assert abs(proxy["metadata"]["duration_us"] - 1_500_000) < 100_000
    runner.decode(Path(proxy["path"]))


def test_real_corrupt_mp4_is_rejected_even_with_approved_signature(runner, tmp_path):
    source = tmp_path / "broken.mp4"
    source.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(24))
    with pytest.raises(MediaError) as error:
        MediaProbe(runner).inspect(source)
    assert error.value.code == "media_probe_failed"


def test_real_proxy_never_overwrites_existing_output(runner, tmp_path):
    source = fixture_video(runner, tmp_path / "source.mp4")
    destination = tmp_path / "existing.mp4"
    destination.write_bytes(b"preserve this")
    with pytest.raises(MediaError) as error:
        runner.proxy(source, destination)
    assert error.value.code == "media_output_exists"
    assert destination.read_bytes() == b"preserve this"
