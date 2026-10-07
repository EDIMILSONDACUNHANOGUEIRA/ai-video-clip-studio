"""Real EDL/mix verification uses only original synthetic local fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError

pytestmark = pytest.mark.real_media


@pytest.fixture
def runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; EDL e mix reais não foram executados.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=120)


def _command(runner, arguments):
    subprocess.run(
        [runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n", *arguments],
        check=True,
        capture_output=True,
        shell=False,
        timeout=40,
    )


def _source(
    runner, path, *, audio=False, moving=False, origin=0, audio_offset=0, duration=3, gated=False
):
    args = ["-copyts", "-f", "lavfi", "-i", f"color=black:size=640x360:rate=30:duration={duration}"]
    video = "0:v"
    filters = []
    if moving:
        args += ["-f", "lavfi", "-i", f"color=red:size=40x40:rate=30:duration={duration}"]
        filters += ["[0:v][1:v]overlay=x='80+140*t':y=160:shortest=1[base]"]
        video = "base"
    filters += [f"[{video}]setpts=PTS+{origin}/TB[v]"]
    if audio:
        index = 2 if moving else 1
        args += ["-f", "lavfi", "-i", f"sine=frequency=880:sample_rate=48000:duration={duration}"]
        gate = ",volume=0:enable='between(t,1,2)'" if gated else ""
        filters += [f"[{index}:a]volume=2{gate},asetpts=PTS+{origin + audio_offset}/TB[a]"]
    args += ["-filter_complex", ";".join(filters), "-map", "[v]"]
    if audio:
        args += ["-map", "[a]", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-map_metadata", "-1", str(path)]
    _command(runner, args)
    return path


def _music(runner, path, *, duration=3, switch=False):
    if switch:
        args = [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000:duration=0.75",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000:duration=1.25",
            "-filter_complex",
            "[0:a][1:a]concat=n=2:v=0:a=1[a]",
            "-map",
            "[a]",
        ]
    else:
        args = [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=220:sample_rate=48000:duration={duration}",
            "-af",
            "volume=2",
        ]
    args += [
        "-c:a",
        "libmp3lame" if path.suffix == ".mp3" else "pcm_s16le",
        "-map_metadata",
        "-1",
        str(path),
    ]
    _command(runner, args)
    return path


def _pcm(runner, path):
    np = pytest.importorskip("numpy")
    data = runner._run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        code="test_audio_failed",
        phase="verify",
    )
    return np.frombuffer(data, dtype="<i2").astype(float) / 32768


def _frame(runner, path, time):
    np = pytest.importorskip("numpy")
    data = runner._run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(time),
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
        code="test_frame_failed",
        phase="verify",
    )
    assert len(data) == 270 * 480 * 3
    return np.frombuffer(data, dtype="uint8").reshape(480, 270, 3)


def _band(samples, start, end, frequency):
    np = pytest.importorskip("numpy")
    part = samples[round(start * 16000) : round(end * 16000)]
    spectrum = np.abs(np.fft.rfft(part * np.hanning(len(part)))) ** 2
    bins = np.fft.rfftfreq(len(part), 1 / 16000)
    return float(np.sqrt(spectrum[(bins > frequency - 20) & (bins < frequency + 20)].sum()))


def test_edl_projects_caption_pixels_audio_and_source_crop_time_with_origin(runner, tmp_path):
    np = pytest.importorskip("numpy")
    source = _source(
        runner, tmp_path / "s.mp4", audio=True, moving=True, origin=3, audio_offset=0.7
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "e.mp4",
        start_us=0,
        end_us=3_000_000,
        keep_intervals=[
            {"start_us": 200_000, "end_us": 600_000},
            {"start_us": 1_200_000, "end_us": 2_200_000},
        ],
        crop={
            "mode": "track",
            "keyframes": [
                {"time_us": 0, "x": 100 / 640, "y": 0.5},
                {"time_us": 3_000_000, "x": 520 / 640, "y": 0.5},
            ],
        },
        words=[
            {"start_us": a, "end_us": b, "text": text, "timestamp_source": "asr_word"}
            for a, b, text in [
                (300_000, 500_000, "ANTES"),
                (800_000, 1_100_000, "REMOVIDO"),
                (1_400_000, 1_700_000, "DEPOIS"),
            ]
        ],
        style={"preset": "Bold", "font_size": 90},
    )
    assert result["output_duration_us"] == 1_400_000
    assert abs(result["duration_us"] - 1_400_000) <= 35_000
    assert result["edit_decision_list"]["intervals"][1]["output_start_us"] == 400_000
    srt = Path(result["caption_paths"]["srt"]).read_text(encoding="utf-8")
    assert "00:00:00,100 --> 00:00:00,300\nANTES" in srt
    assert "00:00:00,600 --> 00:00:00,900\nDEPOIS" in srt and "REMOVIDO" not in srt
    vtt = Path(result["caption_paths"]["vtt"]).read_text(encoding="utf-8")
    assert "00:00:00.600 --> 00:00:00.900" in vtt
    for t in (0.2, 0.8):
        frame = _frame(runner, result["path"], t)
        ys, xs = np.where((frame[:, :, 0] > 160) & (frame[:, :, 1] < 70) & (frame[:, :, 2] < 70))
        assert len(xs) > 100 and abs(float(xs.mean()) - 135) < 10
        assert np.count_nonzero(np.min(frame[360:430], axis=2) > 170) > 50
    assert np.count_nonzero(np.min(_frame(runner, result["path"], 0.5)[360:430], axis=2) > 170) == 0
    pcm = _pcm(runner, result["path"])
    assert float(np.sqrt(np.mean(pcm[:4800] ** 2))) < 0.001
    assert _band(pcm, 0.6, 0.9, 880) > 50
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_music_offset_plays_remainder_once_with_silence_and_no_source_audio(runner, tmp_path):
    np = pytest.importorskip("numpy")
    source = _source(runner, tmp_path / "s.mp4")
    music = _music(runner, tmp_path / "m.wav", switch=True)
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)]
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "m.mp4",
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "center"},
        music={"path": music, "offset_us": 750_000, "volume": 0.7, "ducking": True},
    )
    samples = _pcm(runner, result["path"])
    assert result["metadata"]["audio_codec"] == "aac"
    assert _band(samples, 0.1, 0.5, 220) > _band(samples, 0.1, 0.5, 880) * 30
    assert float(np.sqrt(np.mean(samples[round(1.5 * 16000) : round(2.8 * 16000)] ** 2))) < 0.001
    assert result["music"]["audible_duration_us"] == 1_250_000
    assert "MUSIC_DUCKING_NO_SOURCE_AUDIO" in result["warnings"]
    assert str(tmp_path) not in json.dumps(result["music"])
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)] == hashes


def test_ducking_attenuates_music_band_without_reducing_voice_band(runner, tmp_path):
    source = _source(runner, tmp_path / "s.mp4", audio=True, gated=True, origin=3)
    music = _music(runner, tmp_path / "m.mp3")
    results = []
    for ducking in (False, True):
        result = ClipRenderer(runner).render_clip(
            source,
            tmp_path / f"d{int(ducking)}.mp4",
            start_us=0,
            end_us=3_000_000,
            crop={"mode": "center"},
            music={"path": music, "volume": 0.7, "ducking": ducking},
        )
        results.append(_pcm(runner, result["path"]))
    straight, ducked = results
    assert _band(ducked, 0.3, 0.7, 220) < _band(straight, 0.3, 0.7, 220) * 0.55
    assert _band(ducked, 2.3, 2.7, 220) < _band(straight, 2.3, 2.7, 220) * 0.55
    ratio = _band(ducked, 0.3, 0.7, 880) / _band(straight, 0.3, 0.7, 880)
    assert 0.9 < ratio < 1.1
    assert _band(ducked, 1.6, 1.9, 220) > _band(straight, 1.6, 1.9, 220) * 0.85


def test_music_offset_limit_existing_output_and_render_abort_preserve_objects(runner, tmp_path):
    source, music = (
        _source(runner, tmp_path / "s.mp4"),
        _music(runner, tmp_path / "m.wav", duration=1),
    )
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)]
    with pytest.raises(MediaError) as caught:
        ClipRenderer(runner).render_clip(
            source,
            tmp_path / "bad.mp4",
            start_us=0,
            end_us=3_000_000,
            music={"path": music, "offset_us": 1_000_000},
        )
    assert caught.value.code == "music_offset_invalid" and not (tmp_path / "bad.mp4").exists()

    def abort(event):
        if event["phase"] == "render":
            raise MediaAbort("LEASE_LOST", "A tentativa perdeu sua concessão.")

    with pytest.raises(MediaAbort):
        ClipRenderer(runner).render_clip(
            source,
            tmp_path / "abort.mp4",
            start_us=0,
            end_us=3_000_000,
            crop={"mode": "center"},
            keep_intervals=[
                {"start_us": 0, "end_us": 1_000_000},
                {"start_us": 2_000_000, "end_us": 3_000_000},
            ],
            music={"path": music},
            progress=abort,
        )
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)] == hashes
    assert runner.total_deadline is None


def test_64_spans_and_full_crop_trajectory_preserve_exact_total(runner, tmp_path):
    source = _source(runner, tmp_path / "s.mp4", duration=6)
    intervals = [{"start_us": i * 80_000, "end_us": i * 80_000 + 50_000} for i in range(64)]
    points = [{"time_us": round(i * 6_000_000 / 63), "x": 0.5, "y": 0.5} for i in range(64)]
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "many.mp4",
        start_us=0,
        end_us=6_000_000,
        keep_intervals=intervals,
        crop={"mode": "track", "keyframes": points},
    )
    assert len(result["edit_decision_list"]["intervals"]) == 64
    assert abs(result["duration_us"] - 3_200_000) <= 35_000
    assert not result["metadata"]["has_audio"]
    runner.decode(Path(result["path"]))


def test_music_decode_abort_terminates_before_render_and_preserves_tracks(runner, tmp_path):
    source, music = _source(runner, tmp_path / "s.mp4"), _music(runner, tmp_path / "m.wav")
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)]

    def abort(event):
        if event["phase"] == "music_decode":
            raise MediaAbort("CANCELLED", "A tentativa foi cancelada.")

    with pytest.raises(MediaAbort) as caught:
        ClipRenderer(runner).render_clip(
            source,
            tmp_path / "never.mp4",
            start_us=0,
            end_us=3_000_000,
            music={"path": music},
            progress=abort,
        )
    assert caught.value.code == "CANCELLED"
    assert not (tmp_path / "never.mp4").exists()
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, music)] == hashes


def test_large_generated_graph_loads_from_file_on_actual_ffmpeg9(runner, tmp_path, monkeypatch):
    from workers.rendering import clips

    original = clips._edited_filters

    def padded(*args, **kwargs):
        filters = original(*args, **kwargs)
        filters[0] += " " * 30_000
        return filters

    monkeypatch.setattr(clips, "_edited_filters", padded)
    source = _source(runner, tmp_path / "s.mp4")
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "g.mp4",
        start_us=0,
        end_us=1_000_000,
        crop={"mode": "center"},
        keep_intervals=[{"start_us": 0, "end_us": 1_000_000}],
    )
    assert abs(result["duration_us"] - 1_000_000) <= 35_000
    graph = Path(result["caption_paths"]["ass"]).parent / "render.filters"
    assert graph.is_file() and len(graph.read_text(encoding="utf-8")) > 30_000
