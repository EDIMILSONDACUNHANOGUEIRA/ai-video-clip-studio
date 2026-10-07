"""Actual optional OCIO/OTIO C++ bindings; no fake provider or inferred identity."""
import hashlib
import json
import subprocess
from uuid import uuid4

import pytest

from backend.schemas.color import ColorProfile
from workers.advanced.color import bake_color_cube, preview_color, transform_rgb
from workers.advanced.timeline import canonical_from_edl, export_otio, validate_otio
from workers.rendering.edl import edit_decision_list


def timeline():
    return canonical_from_edl(
        video_id=uuid4(), clip_id=uuid4(), revision=2, source_duration_us=90_000_000,
        edl=edit_decision_list(1_000_001, 12_000_002, [{"start_us": 1_000_001, "end_us": 3_000_002}, {"start_us": 5_000_002, "end_us": 12_000_002}]),
        fps_numerator=30000, fps_denominator=1001,
    )


def test_real_otio_native_roundtrip_exact_microseconds_2997_no_source_paths():
    pytest.importorskip("opentimelineio")
    value = timeline()
    document = {"start_us": 1_000_001, "end_us": 12_000_002, "caption_style": "Bold",
                "captions": [{"start_us": 1_000_101, "end_us": 2_500_001, "text": "Texto fictício"}],
                "__ai_edit": {"private_path": "C:/private/media/source.mp4", "raw_prompt": "omitted"}}
    before = json.dumps(document, sort_keys=True)
    content = export_otio(value, document)
    parsed = validate_otio(content, video_id=value.video_id, clip_id=value.clip_id, source_duration_us=value.source_duration_us)
    assert parsed == value
    assert f"studio-media/{value.video_id}" in content
    assert "private_path" not in content and "C:/private" not in content and "raw_prompt" not in content
    assert "Texto fictício" in content
    assert json.dumps(document, sort_keys=True) == before


@pytest.mark.parametrize("change", [
    lambda raw: raw["tracks"]["children"][0]["children"][0]["media_references"]["DEFAULT_MEDIA"].update(target_url="file:///etc/passwd"),
    lambda raw: raw["tracks"]["children"][0]["children"][0]["source_range"]["start_time"].update(value=999),
    lambda raw: raw["tracks"]["children"][0]["children"][0].update(enabled=False),
    lambda raw: raw["metadata"]["clip_studio"].update(video_id=str(uuid4())),
    lambda raw: raw["metadata"]["clip_studio"]["editorial"].update(ffmpeg_command="-i malicious"),
])
def test_real_otio_import_rejects_foreign_paths_inconsistent_times_and_commands(change):
    pytest.importorskip("opentimelineio")
    value = timeline()
    raw = json.loads(export_otio(value))
    change(raw)
    with pytest.raises(ValueError):
        validate_otio(json.dumps(raw), video_id=value.video_id, clip_id=value.clip_id, source_duration_us=value.source_duration_us)


def test_real_ocio_identity_exposure_saturation_warm_and_generated_cube():
    pytest.importorskip("PyOpenColorIO")
    np = pytest.importorskip("numpy")
    pixels = np.asarray([[0, 0.5, 1], [0.25, 0.25, 0.25], [0.6, 0.2, 0.1]], dtype=np.float32)
    original = pixels.copy()
    assert np.array_equal(transform_rgb(ColorProfile(), pixels), pixels)
    bright = transform_rgb(ColorProfile(exposure_stops=1.0), pixels)
    assert bright[1, 0] == pytest.approx(0.25 * 2 ** (1 / 2.4), abs=1e-5)
    warm = preview_color(ColorProfile(preset="warm"), pixels.tolist())
    assert warm.pixels[1][0] > warm.pixels[1][1] > warm.pixels[1][2]
    cube = bake_color_cube(ColorProfile(preset="warm"))
    assert cube.count(b"\n") == 33**3 + 5 and b"LUT_3D_SIZE 33" in cube
    assert hashlib.sha256(cube).hexdigest() == warm.lut_sha256
    assert np.array_equal(pixels, original)


@pytest.mark.real_media
def test_real_ocio_cpu_preview_matches_ffmpeg_lut3d_float_pixels(tmp_path, media_paths):
    pytest.importorskip("PyOpenColorIO")
    np = pytest.importorskip("numpy")
    profile = ColorProfile(preset="warm", exposure_stops=0.15, saturation=0.95)
    rgb = np.random.default_rng(19).uniform(0.1, 0.85, (16, 3)).astype("float32")
    planar = np.concatenate([rgb[:, 1], rgb[:, 2], rgb[:, 0]]).astype("<f4").tobytes()
    (tmp_path / "source.raw").write_bytes(planar)
    source_digest = hashlib.sha256(planar).hexdigest()
    (tmp_path / "color.cube").write_bytes(bake_color_cube(profile))
    result = subprocess.run([media_paths[0], "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-s", "4x4", "-i", "source.raw", "-vf", "lut3d=file=color.cube:interp=trilinear", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "output.raw"], cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    values = np.frombuffer((tmp_path / "output.raw").read_bytes(), dtype="<f4").reshape(3, 16)
    rendered = np.stack([values[2], values[0], values[1]], axis=1)
    expected = transform_rgb(profile, rgb)
    assert float(np.abs(rendered - expected).max()) < 0.0015
    assert hashlib.sha256((tmp_path / "source.raw").read_bytes()).hexdigest() == source_digest
