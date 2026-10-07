"""Actual renderer bytes, independent procedural PCM and decoded pixel checks."""

import hashlib
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
import test_professional_pipeline_real as real

from backend.schemas.color import ColorProfile
from workers.advanced.color import bake_color_cube, transform_rgb
from workers.advanced.pipeline import exported_srt_cues, prepare_voice_pcm
from workers.ai_editor.compiler import SoundCue
from workers.ai_editor.sounds import LocalSound
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaError, MediaProbe

pytestmark = pytest.mark.real_media
advanced_runner = real.advanced_runner
RATE = 48_000
KEEP = [{"start_us": 2_100_000, "end_us": 2_700_000}, {"start_us": 4_000_000, "end_us": 4_900_000}]
SEGMENTS = [
    {"start_us": 2_200_000, "end_us": 2_500_000, "text": "Começo fictício"},
    {"start_us": 4_200_000, "end_us": 4_700_000, "text": "Final fictício"},
]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_pcm(path, samples):
    samples = np.asarray(samples, dtype="<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    return path


def read_pcm(path):
    with wave.open(str(path), "rb") as stream:
        assert (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) == (RATE, 2, 2)
        return np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").reshape(-1, 2)


def run(runner, arguments):
    return subprocess.run(
        [runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", *arguments],
        capture_output=True,
        check=True,
        timeout=45,
    ).stdout


def source_fixture(runner, directory):
    t = np.arange(RATE * 6) / RATE
    frequency = np.where(t < 3.5, 190, 330)
    samples = np.column_stack(
        (np.sin(2 * np.pi * frequency * t), np.cos(2 * np.pi * frequency * t))
    )
    samples = np.round(samples * 5000).astype("<i2")
    pcm = write_pcm(directory / "source-original.wav", samples)
    path = directory / "source.mov"
    run(
        runner,
        [
            "-n",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x606060:size=160x284:rate=30:duration=6",
            "-i",
            str(pcm),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
    )
    return path, samples


def render(runner, source, destination, **options):
    return ClipRenderer(runner).render_clip(
        source,
        destination,
        start_us=2_000_000,
        end_us=5_000_000,
        keep_intervals=KEEP,
        segments=SEGMENTS,
        crop={"mode": "fit"},
        **options,
    )


def decoded_audio(runner, path):
    return np.frombuffer(
        run(
            runner,
            [
                "-i",
                str(path),
                "-vn",
                "-ac",
                "2",
                "-ar",
                str(RATE),
                "-f",
                "f32le",
                "pipe:1",
            ],
        ),
        dtype="<f4",
    ).reshape(-1, 2)[:72_000]


def decoded_pixel(runner, path):
    raw = run(
        runner,
        [
            "-ss",
            "0.3",
            "-i",
            str(path),
            "-vf",
            "crop=32:32:520:600",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).mean(axis=0) / 255


def tone_amplitude(samples, frequency):
    values = samples[:, 0].astype(float)
    t = np.arange(len(values)) / RATE
    return 2 * abs(np.dot(values, np.exp(-2j * np.pi * frequency * t))) / len(values)


def test_nonzero_edl_pcm_matches_independent_source_samples_exactly(advanced_runner, tmp_path):
    source, original = source_fixture(advanced_runner, tmp_path)
    before = digest(source)
    edl = edit_decision_list(2_000_000, 5_000_000, KEEP)
    metadata = MediaProbe(advanced_runner).inspect(source)
    output = prepare_voice_pcm(
        source, tmp_path / "edited.wav", metadata, edl, runner=advanced_runner
    )
    expected = np.concatenate([original[100_800:129_600], original[192_000:235_200]])
    actual = read_pcm(output)
    assert actual.shape == expected.shape == (72_000, 2)
    # Input is uncompressed PCM, so this catches seek/concat/sample offsets, not codec noise.
    assert np.array_equal(actual, expected)
    assert digest(source) == before


def test_override_keeps_output_timeline_and_mixes_music_and_sfx(advanced_runner, tmp_path):
    source, _ = source_fixture(advanced_runner, tmp_path)
    t = np.arange(72_000) / RATE
    frequencies = np.where(t < 0.6, 1250, 1450)
    signal = np.sin(2 * np.pi * frequencies * t) * 6000
    override = write_pcm(tmp_path / "voice-override.wav", np.column_stack((signal, signal)))
    music_signal = np.sin(2 * np.pi * 220 * np.arange(96_000) / RATE) * 5000
    music = write_pcm(tmp_path / "music.wav", np.column_stack((music_signal, music_signal)))
    sfx_signal = np.sin(2 * np.pi * 3300 * np.arange(9600) / RATE) * 9000
    sfx = write_pcm(tmp_path / "sfx.wav", np.column_stack((sfx_signal, sfx_signal)))
    inputs = {path: digest(path) for path in (source, override, music, sfx)}
    voice_only = render(
        advanced_runner, source, tmp_path / "voice-only.mp4", voice_override=override
    )
    mixed = render(
        advanced_runner,
        source,
        tmp_path / "mixed.mp4",
        voice_override=override,
        music={"path": music, "volume": 0.2, "ducking": False},
        sounds=(
            SoundCue(
                900_000, 1_100_000, 0.1, LocalSound(sfx, digest(sfx), 200_000, {"license": "owned"})
            ),
        ),
    )
    decoded = decoded_audio(advanced_runner, voice_only["path"])
    control = read_pcm(override).astype(float) / 32768
    assert decoded.shape == control.shape
    assert np.corrcoef(decoded[2000:-2000, 0], control[2000:-2000, 0])[0, 1] > 0.99
    audible = decoded_audio(advanced_runner, mixed["path"])
    assert tone_amplitude(audible[6000:24_000], 1250) > 0.15
    assert tone_amplitude(audible[34_000:42_000], 1450) > 0.15
    assert tone_amplitude(audible[6000:24_000], 220) > 0.02
    assert tone_amplitude(audible[44_000:50_000], 3300) > 0.015
    assert tone_amplitude(audible[6000:24_000], 190) < 0.002
    for result in (voice_only, mixed):
        assert result["output_duration_us"] == 1_500_000
        assert abs(result["duration_us"] - 1_500_000) <= 35_000
        assert exported_srt_cues(Path(result["caption_paths"]["srt"])) == [
            {"start_us": 100_000, "end_us": 400_000, "text": "Começo fictício"},
            {"start_us": 800_000, "end_us": 1_300_000, "text": "Final fictício"},
        ]
    for path, before in inputs.items():
        assert digest(path) == before


def test_opt_out_export_bytes_and_color_pixels_preserve_caption_sidecars(advanced_runner, tmp_path):
    pytest.importorskip("PyOpenColorIO")
    source, _ = source_fixture(advanced_runner, tmp_path)
    source_sha = digest(source)
    original = render(advanced_runner, source, tmp_path / "baseline.mp4")
    opt_out = render(
        advanced_runner, source, tmp_path / "opt-out.mp4", voice_override=None, color_lut=None
    )
    assert digest(original["path"]) == digest(opt_out["path"])
    profile = ColorProfile(preset="warm", exposure_stops=0.7, saturation=0.85)
    lut = tmp_path / "approved.cube"
    lut.write_bytes(bake_color_cube(profile))
    lut_sha = digest(lut)
    colored = render(advanced_runner, source, tmp_path / "colored.mp4", color_lut=lut)
    before_pixel = decoded_pixel(advanced_runner, original["path"])
    after_pixel = decoded_pixel(advanced_runner, colored["path"])
    expected = transform_rgb(profile, [before_pixel])[0]
    assert np.abs(after_pixel - expected).max() < 0.025
    assert after_pixel.mean() > before_pixel.mean() + 0.05
    for extension in ("srt", "vtt", "ass"):
        assert digest(original["caption_paths"][extension]) == digest(
            colored["caption_paths"][extension]
        )
    assert (
        np.corrcoef(
            decoded_audio(advanced_runner, original["path"])[2000:-2000, 0],
            decoded_audio(advanced_runner, colored["path"])[2000:-2000, 0],
        )[0, 1]
        > 0.999
    )
    assert digest(source) == source_sha and digest(lut) == lut_sha


@pytest.mark.parametrize(
    "rate,channels,frames", [(44_100, 2, 66_150), (48_000, 2, 24_000), (48_000, 1, 72_000)]
)
def test_override_rejects_wrong_pcm_contract(advanced_runner, tmp_path, rate, channels, frames):
    source, _ = source_fixture(advanced_runner, tmp_path)
    path = tmp_path / "wrong-override.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(np.zeros(frames * channels, dtype="<i2").tobytes())
    if channels == 1:
        # Renderer explicitly accepts mono and converts it to stereo; the prepared
        # professional pipeline still always emits stereo.
        result = render(advanced_runner, source, tmp_path / "mono.mp4", voice_override=path)
        assert result["output_duration_us"] == 1_500_000
    else:
        with pytest.raises(MediaError) as error:
            render(advanced_runner, source, tmp_path / "invalid.mp4", voice_override=path)
        assert error.value.code == "VOICE_OVERRIDE_INVALID"
        assert not (tmp_path / "invalid.mp4").exists()
