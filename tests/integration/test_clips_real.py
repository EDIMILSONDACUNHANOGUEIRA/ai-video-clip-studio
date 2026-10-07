"""Actual vertical renders of synthetic, nonpersonal media and trajectories."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from workers.reframing import ReframePlanner
from workers.reframing.tracking import MODEL_SHA256
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaProbe

pytestmark = pytest.mark.real_media


@pytest.fixture
def runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; os renders reais desta suíte não foram executados.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=120)


def _fixture(runner, path, *, moving=False, audio=False, origin=0, audio_offset=0):
    command = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-copyts",
        "-f",
        "lavfi",
        "-i",
        "color=black:size=640x360:rate=30:duration=3",
    ]
    filters = []
    if moving:
        command.extend(["-f", "lavfi", "-i", "color=red:size=40x40:rate=30:duration=3"])
        filters.append("[0:v][1:v]overlay=x='80+140*t':y=160:shortest=1[base]")
        video = "base"
    else:
        video = "0:v"
    filters.append(f"[{video}]setpts=PTS+{origin}/TB[v]")
    if audio:
        audio_index = 2 if moving else 1
        command.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.3"])
        filters.append(f"[{audio_index}:a]asetpts=PTS+{origin + audio_offset}/TB[a]")
    command.extend(["-filter_complex", ";".join(filters), "-map", "[v]"])
    if audio:
        command.extend(["-map", "[a]", "-c:a", "aac"])
    command.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)])
    subprocess.run(command, check=True, shell=False, capture_output=True, timeout=40)
    return path


def _frame(runner, path, seconds):
    np = pytest.importorskip("numpy", reason="NumPy ausente; verificação dos pixels não executada.")
    output = runner._run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(seconds),
            "-i",
            str(path),
            "-vf",
            "scale=270:480",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        code="fixture_frame_failed",
        phase="verify",
    )
    assert len(output) == 270 * 480 * 3
    return np.frombuffer(output, dtype=np.uint8).reshape((480, 270, 3))


def _red_center(frame):
    np = pytest.importorskip("numpy")
    mask = (frame[:, :, 0] > 160) & (frame[:, :, 1] < 70) & (frame[:, :, 2] < 70)
    ys, xs = np.where(mask)
    assert len(xs) > 100, "O objeto móvel desapareceu do recorte."
    return float(xs.mean()), float(ys.mean())


def test_manual_full_trajectory_is_actually_rendered_and_source_is_immutable(runner, tmp_path):
    source = _fixture(runner, tmp_path / "moving.mp4", moving=True)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "tracked.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={
            "mode": "track",
            "keyframes": [
                {"time_us": 0, "x": 100 / 640, "y": 0.5},
                {"time_us": 1_500_000, "x": 310 / 640, "y": 0.5},
                {"time_us": 3_000_000, "x": 520 / 640, "y": 0.5},
            ],
        },
    )
    assert (result["width"], result["height"]) == (1080, 1920)
    assert result["metadata"]["video_codec"] == "h264"
    assert result["metadata"]["avg_frame_rate"] == "30/1"
    assert not result["metadata"]["has_audio"]
    for seconds in (0.2, 1.5, 2.7):
        x, y = _red_center(_frame(runner, result["path"], seconds))
        assert abs(x - 135) < 10 and abs(y - 240) < 12
    assert len(result["crop_track"]["keyframes"]) == 3
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    data = Path(result["path"]).read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")  # faststart, not only flag presence.
    runner.decode(Path(result["path"]))


def test_haar_model_is_verified_and_motion_fallback_produces_used_trajectory(runner, tmp_path):
    pytest.importorskip("cv2", reason="OpenCV ausente; detector e tracking reais não executados.")
    source = _fixture(runner, tmp_path / "motion.mp4", moving=True)
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "auto.mp4", start_us=0, end_us=3_000_000, crop={"mode": "auto"}
    )
    track = result["crop_track"]
    assert track["model_sha256"] == MODEL_SHA256
    assert 2 <= track["analyzed_frames"] <= 48
    assert track["face_frames"] == 0 and track["motion_frames"] > 0
    assert "NO_FACE_DETECTED_MOTION_OR_CENTER_USED" in track["warnings"]
    assert max(p["x"] for p in track["keyframes"]) - min(p["x"] for p in track["keyframes"]) > 0.35
    centers = [_red_center(_frame(runner, result["path"], t))[0] for t in (0.5, 1.5, 2.7)]
    assert all(25 < x < 245 for x in centers)  # Smoothing can lag, but ROI stays in frame.
    assert not any("FACE_MODEL_UNVERIFIED" in warning for warning in track["warnings"])


def test_burned_caption_pixels_match_srt_vtt_interval_with_windows_special_paths(runner, tmp_path):
    folder = tmp_path / "espaço a'b, [x];"
    folder.mkdir()
    source = _fixture(runner, folder / "source.mp4")
    result = ClipRenderer(runner).render_clip(
        source,
        folder / "captioned.mp4",
        start_us=500_000,
        end_us=2_500_000,
        words=[
            {
                "start_us": 1_000_000,
                "end_us": 1_800_000,
                "text": "TEXTO VISÍVEL",
                "timestamp_source": "asr_word",
            }
        ],
        style={"preset": "Bold", "font_size": 80, "y": 0.75},
        crop={"mode": "center"},
    )
    np = pytest.importorskip("numpy")
    before, during, after = (_frame(runner, result["path"], t) for t in (0.2, 0.8, 1.7))

    def bright(frame):
        return int(np.count_nonzero(np.min(frame[320:410], axis=2) > 170))

    assert bright(before) == 0 and bright(after) == 0
    assert bright(during) > 100
    assert "00:00:00,500 --> 00:00:01,300" in Path(result["caption_paths"]["srt"]).read_text(
        encoding="utf-8"
    )
    assert "00:00:00.500 --> 00:00:01.300" in Path(result["caption_paths"]["vtt"]).read_text(
        encoding="utf-8"
    )


def test_nonzero_video_origin_and_delayed_audio_keep_one_canonical_interval(runner, tmp_path):
    source = _fixture(runner, tmp_path / "offset.mp4", audio=True, origin=3, audio_offset=0.7)
    metadata = MediaProbe(runner).inspect(source)
    assert metadata["canonical_origin_us"] == 3_000_000
    assert 650_000 < metadata["audio_origin_us"] < 750_000
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "offset-cut.mp4",
        start_us=200_000,
        end_us=1_700_000,
        crop={"mode": "center"},
        volume=0.5,
    )
    assert result["source_interval"]["absolute_start_us"] == 3_200_000
    assert abs(result["duration_us"] - 1_500_000) <= 35_000
    assert result["metadata"]["audio_codec"] == "aac"
    np = pytest.importorskip("numpy")
    data = runner._run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-i",
            result["path"],
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        code="fixture_audio_failed",
        phase="verify",
    )
    samples = np.frombuffer(data, dtype="<i2").astype(float)
    assert float(np.sqrt(np.mean(samples[:4800] ** 2))) < 20
    assert float(np.sqrt(np.mean(samples[11_200:16_000] ** 2))) > 500
    assert result["metadata"]["video_start_us"] == 0
    runner.decode(Path(result["path"]))


def test_fit_mode_letterboxes_and_manual_zoom_renders(runner, tmp_path):
    source = _fixture(runner, tmp_path / "fit-source.mp4", moving=True)
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "fit.mp4", start_us=0, end_us=1_000_000, crop={"mode": "fit"}
    )
    frame = _frame(runner, result["path"], 0.5)
    x, y = _red_center(frame)
    assert 40 < x < 110 and abs(y - 240) < 8
    assert frame[:100].max() < 10 and frame[380:].max() < 10
    zoom = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "zoom.mp4",
        start_us=0,
        end_us=1_000_000,
        crop={"mode": "center", "zoom": 2, "x": 170 / 640, "y": 0.5},
    )
    assert zoom["crop_track"]["zoom"] == 2
    _red_center(_frame(runner, zoom["path"], 0.5))


def test_existing_output_and_expired_deadline_do_not_touch_source(runner, tmp_path):
    source = _fixture(runner, tmp_path / "source.mp4")
    existing = tmp_path / "existing.mp4"
    existing.write_bytes(b"previous artifact")
    with pytest.raises(MediaError) as caught:
        ClipRenderer(runner).render_clip(source, existing, start_us=0, end_us=1_000_000)
    assert (
        caught.value.code == "media_output_exists" and existing.read_bytes() == b"previous artifact"
    )
    with pytest.raises(MediaError) as caught:
        ClipRenderer(runner).render_clip(
            source, tmp_path / "deadline.mp4", start_us=0, end_us=1_000_000, timeout=1e-9
        )
    assert caught.value.code == "media_timeout"
    assert not (tmp_path / "deadline.mp4").exists()


def test_tracking_lease_loss_propagates_before_render(runner, tmp_path):
    source = _fixture(runner, tmp_path / "source.mp4", moving=True)

    def lost(event):
        if event["phase"] == "reframe":
            raise MediaAbort("LEASE_LOST", "A tentativa perdeu sua concessão.")

    with pytest.raises(MediaAbort) as caught:
        ReframePlanner(runner).plan(
            source, MediaProbe(runner).inspect(source), start_us=0, end_us=1_000_000, progress=lost
        )
    assert caught.value.code == "LEASE_LOST"


def test_actual_karaoke_progresses_highlight_in_rendered_pixels(runner, tmp_path):
    source = _fixture(runner, tmp_path / "karaoke-source.mp4")
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "karaoke.mp4",
        start_us=0,
        end_us=2_000_000,
        words=[
            {"start_us": 200_000, "end_us": 700_000, "text": "UM", "timestamp_source": "asr_word"},
            {
                "start_us": 800_000,
                "end_us": 1_300_000,
                "text": "DOIS",
                "timestamp_source": "asr_word",
            },
        ],
        style={"preset": "Karaoke", "font_size": 90},
        crop={"mode": "center"},
    )
    np = pytest.importorskip("numpy")
    yellow_counts = []
    for seconds in (0.25, 0.65, 1.1, 1.5):
        frame = _frame(runner, result["path"], seconds)
        yellow_counts.append(
            int(
                np.count_nonzero(
                    (frame[:, :, 0] > 180) & (frame[:, :, 1] > 130) & (frame[:, :, 2] < 100)
                )
            )
        )
    assert yellow_counts[1] > yellow_counts[0]
    assert yellow_counts[2] > yellow_counts[1]
    assert yellow_counts[3] == 0
    assert result["captions"]["karaoke_enabled"]


def test_auto_samples_respect_nonzero_source_origin(runner, tmp_path):
    source = _fixture(runner, tmp_path / "origin-moving.mp4", moving=True, origin=3)
    metadata = MediaProbe(runner).inspect(source)
    plan = ReframePlanner(runner, max_frames=6).plan(source, metadata, start_us=0, end_us=2_500_000)
    assert plan["analyzed_frames"] == 6
    assert plan["motion_frames"] > 0
    assert "REFRAME_SAMPLE_MISSING_CENTER_FALLBACK" not in plan["warnings"]


def test_public_domain_local_face_fixture_detects_tracks_and_renders(runner, tmp_path):
    """Opt-in fixture stays outside the repository; tests never download it.

    The scikit-image v0.25.2 registry authenticates these bytes. Primary
    documentation attributes the image to NASA/public domain. This tests face
    location only and does not identify a person or export face data.
    """
    fixture = os.environ.get("STUDIO_PUBLIC_FACE_FIXTURE")
    if not fixture or not Path(fixture).is_file():
        pytest.skip(
            "Fixture pública de rosto local ausente; detecção positiva não executada nesta rodada."
        )
    fixture = Path(fixture).resolve()
    assert (
        hashlib.sha256(fixture.read_bytes()).hexdigest()
        == "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5"
    )
    cv2 = pytest.importorskip("cv2", reason="OpenCV ausente; detecção positiva não executada.")
    source = tmp_path / "public-fixture.mp4"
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
            "color=black:size=640x360:rate=30:duration=3",
            "-loop",
            "1",
            "-framerate",
            "30",
            "-i",
            str(fixture),
            "-filter_complex",
            "[1:v]scale=336:336[fg];[0:v][fg]overlay=x='10+85*t':y=12:shortest=1[v]",
            "-map",
            "[v]",
            "-t",
            "3",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            str(source),
        ],
        check=True,
        shell=False,
        capture_output=True,
        timeout=40,
    )
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "face-track.mp4", start_us=0, end_us=3_000_000
    )
    track = result["crop_track"]
    assert track["model_sha256"] == MODEL_SHA256
    assert track["face_frames"] >= 5
    assert track["keyframes"][-1]["x"] - track["keyframes"][0]["x"] > 0.25
    assert (
        max(
            abs(b["x"] - a["x"])
            for a, b in zip(track["keyframes"], track["keyframes"][1:], strict=False)
        )
        < 0.2
    )
    detector = cv2.CascadeClassifier(
        str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
    )
    for seconds in (0.5, 1.5, 2.5):
        frame = _frame(runner, result["path"], seconds)
        faces = detector.detectMultiScale(
            cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), minNeighbors=4, minSize=(24, 24)
        )
        assert len(faces) >= 1
        face = max(faces, key=lambda bounds: int(bounds[2]) * int(bounds[3]))
        assert 45 < face[0] + face[2] / 2 < 225
    assert "NO_FACE_DETECTED_MOTION_OR_CENTER_USED" not in track["warnings"]
