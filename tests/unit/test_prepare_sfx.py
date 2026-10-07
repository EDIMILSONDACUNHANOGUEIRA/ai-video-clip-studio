"""Original PCM assets are usable, quiet, reproducible and non-destructive."""

import hashlib
import json
import math
import struct
import subprocess
import wave
from uuid import uuid4

import pytest

from backend.schemas.editing import EditingContext, EditingOptions
from scripts import prepare_sfx as preparation
from workers.ai_editor import AIEditingDirector, ReviewerAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.sounds import LocalSoundLibrary
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner


@pytest.mark.parametrize("asset_id", ["soft_impact", "click", "whoosh"])
def test_generated_pcm_has_safe_level_envelope_and_real_library_provenance(tmp_path, asset_id):
    root = tmp_path / "library"
    report = preparation.prepare_sfx(root, write=True)
    sound = LocalSoundLibrary(root).resolve(asset_id)
    assert sound is not None
    assert sound.attribution["license"] == "owned"
    assert sound.attribution["author"] == "ClipStudio local synthesizer"
    assert "procedural integer DSP" in sound.attribution["origin"]
    assert sound.attribution["authorization_declared"] is True
    assert sound.checksum == hashlib.sha256(sound.path.read_bytes()).hexdigest()
    assert LocalSoundLibrary(root).resolve(asset_id, "0" * 64) is None
    with wave.open(str(sound.path), "rb") as stream:
        assert (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) == (
            1,
            2,
            48000,
        )
        assert stream.getcomptype() == "NONE"
        samples = struct.unpack(f"<{stream.getnframes()}h", stream.readframes(stream.getnframes()))
    peak = max(abs(sample) for sample in samples) / 32768
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768
    mean = sum(samples) / len(samples) / 32768
    assert samples[0] == samples[-1] == 0
    assert 0.1 <= peak <= 0.17
    assert 0.005 < rms < 0.075
    assert abs(mean) < 0.006
    assert 0 < sound.duration_us <= 350_000
    measured = next(item for item in report["assets"] if item["id"] == asset_id)
    assert measured["duration_us"] == sound.duration_us
    assert measured["peak"] == pytest.approx(peak, abs=0.000001)
    # Current SoundEffectAction's maximum gain keeps this accent below 0.021 full scale.
    assert peak * 0.12 < 0.021


def test_samples_are_distinct_and_repeatable_without_external_inputs():
    first, files = preparation.generated_assets()
    second, repeated = preparation.generated_assets()
    assert first == second and files == repeated
    assert len({entry["sha256"] for entry in first["assets"]}) == 3
    assert set(files) == {
        "deterministic_safe_soft_impact.wav",
        "deterministic_safe_click.wav",
        "deterministic_safe_whoosh.wav",
    }


def test_default_and_explicit_dry_run_do_not_create_a_directory(tmp_path, capsys):
    root = tmp_path / "absent"
    report = preparation.prepare_sfx(root)
    assert report["dry_run"] and report["external_requests"] == 0
    assert not root.exists()
    assert preparation.main(["--destination", str(root), "--dry-run"]) == 0
    assert not root.exists()
    assert json.loads(capsys.readouterr().out)["dry_run"] is True


def test_idempotent_preparation_keeps_every_existing_byte_and_mtime(tmp_path):
    root = tmp_path / "library"
    preparation.prepare_sfx(root, write=True)
    original = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()}
    report = preparation.prepare_sfx(root, write=True)
    assert report["manifest_action"] == "reuse"
    assert all(item["action"] == "reuse" for item in report["assets"])
    assert original == {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in root.iterdir()
    }


def test_empty_initializer_requires_explicit_population_permission(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    original = b'{"version":1,"assets":[]}\n'
    (root / "manifest.json").write_bytes(original)
    with pytest.raises(preparation.PreparationError, match="MANIFEST_CONFLICT"):
        preparation.prepare_sfx(root, write=True)
    assert list(root.iterdir()) == [root / "manifest.json"]
    assert (root / "manifest.json").read_bytes() == original
    result = preparation.prepare_sfx(root, write=True, populate_empty_manifest=True)
    assert result["manifest_action"] == "populate_empty"
    assert len(json.loads((root / "manifest.json").read_bytes())["assets"]) == 3
    assert all(LocalSoundLibrary(root).resolve(identifier) for identifier in preparation.SPECS)


@pytest.mark.parametrize(
    "document",
    [
        {"version": 1, "assets": [], "private_catalog_metadata": "keep"},
        {"version": 1, "assets": [{"id": "my_original"}]},
        {"version": 2, "assets": []},
        {"version": True, "assets": []},
        ["not a manifest"],
    ],
)
def test_custom_manifest_is_preserved_even_with_empty_population_flag(tmp_path, document):
    root = tmp_path / "library"
    root.mkdir()
    original = json.dumps(document).encode()
    (root / "manifest.json").write_bytes(original)
    with pytest.raises(preparation.PreparationError, match="MANIFEST_CONFLICT"):
        preparation.prepare_sfx(root, write=True, populate_empty_manifest=True)
    assert (root / "manifest.json").read_bytes() == original
    assert len(list(root.iterdir())) == 1


def test_malformed_manifest_is_not_repaired_or_replaced(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    original = b"incomplete original catalog"
    (root / "manifest.json").write_bytes(original)
    with pytest.raises(preparation.PreparationError):
        preparation.prepare_sfx(root, write=True, populate_empty_manifest=True)
    assert (root / "manifest.json").read_bytes() == original
    assert len(list(root.iterdir())) == 1


def test_wav_filename_collision_fails_before_writing_other_files(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    owned = root / "deterministic_safe_soft_impact.wav"
    original = b"fictitious user owned file"
    owned.write_bytes(original)
    with pytest.raises(preparation.PreparationError, match="WAV_CONFLICT"):
        preparation.prepare_sfx(root, write=True)
    assert owned.read_bytes() == original
    assert list(root.iterdir()) == [owned]


def test_unrelated_files_are_neither_read_nor_changed(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    owned = root / "my-owned-sound.wav"
    owned.write_bytes(b"fictitious unrelated original")
    before = owned.stat().st_mtime_ns
    preparation.prepare_sfx(root, write=True)
    assert owned.read_bytes() == b"fictitious unrelated original"
    assert owned.stat().st_mtime_ns == before


def test_missing_original_generated_file_can_be_recovered_without_touching_other_assets(tmp_path):
    root = tmp_path / "library"
    _, files = preparation.generated_assets()
    root.mkdir()
    manifest, _ = preparation.generated_assets()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    keep = root / "deterministic_safe_soft_impact.wav"
    keep.write_bytes(files[keep.name])
    before = keep.stat().st_mtime_ns
    preparation.prepare_sfx(root, write=True)
    assert keep.stat().st_mtime_ns == before
    assert all(LocalSoundLibrary(root).resolve(identifier) for identifier in preparation.SPECS)


def test_partial_creation_failure_preserves_files_and_does_not_publish_manifest(
    tmp_path, monkeypatch
):
    root = tmp_path / "library"
    original_write = preparation._write_new

    def failing_write(path, content):
        if path.name == "deterministic_safe_click.wav":
            raise OSError("fictitious disk failure")
        original_write(path, content)

    monkeypatch.setattr(preparation, "_write_new", failing_write)
    with pytest.raises(OSError):
        preparation.prepare_sfx(root, write=True)
    assert (root / "deterministic_safe_soft_impact.wav").exists()
    assert not (root / "manifest.json").exists()
    assert not (root / "deterministic_safe_click.wav").exists()


def test_catalog_changed_during_creation_is_not_overwritten(tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    (root / "manifest.json").write_text('{"version":1,"assets":[]}', encoding="utf-8")
    changed = b'{"version":1,"assets":[],"new_owner_metadata":"keep"}'
    original_write = preparation._write_new

    def concurrent_write(path, content):
        original_write(path, content)
        if path.name == "deterministic_safe_soft_impact.wav":
            (root / "manifest.json").write_bytes(changed)

    monkeypatch.setattr(preparation, "_write_new", concurrent_write)
    with pytest.raises(preparation.PreparationError, match="MANIFEST_CHANGED"):
        preparation.prepare_sfx(root, write=True, populate_empty_manifest=True)
    assert (root / "manifest.json").read_bytes() == changed


@pytest.mark.parametrize("check", ["is_symlink", "is_junction"])
def test_redirected_destination_is_rejected_before_creation(tmp_path, monkeypatch, check):
    root = tmp_path / "redirected"
    original = getattr(type(root), check)
    monkeypatch.setattr(type(root), check, lambda path: path == root or original(path))
    with pytest.raises(preparation.PreparationError, match="SYMLINK_OR_JUNCTION"):
        preparation.prepare_sfx(root, write=True)
    assert not root.exists()


def test_modified_generated_wav_is_rejected_by_real_library(tmp_path):
    root = tmp_path / "library"
    preparation.prepare_sfx(root, write=True)
    path = root / "deterministic_safe_soft_impact.wav"
    content = bytearray(path.read_bytes())
    content[-5] ^= 1
    path.write_bytes(content)
    assert LocalSoundLibrary(root).resolve("soft_impact") is None
    with pytest.raises(preparation.PreparationError, match="WAV_CONFLICT"):
        preparation.prepare_sfx(root, write=True)


def test_cli_requires_opt_in_to_write(tmp_path, capsys):
    root = tmp_path / "library"
    assert preparation.main(["--destination", str(root)]) == 0
    assert not root.exists()
    capsys.readouterr()
    assert preparation.main(["--destination", str(root), "--write"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] is False and report["external_requests"] == 0
    assert len(report["assets"]) == 3


def test_unknown_sound_id_does_not_create_or_read_any_asset():
    with pytest.raises(preparation.PreparationError, match="ID_INVALID"):
        preparation.synthesize("arbitrary_client_path")


@pytest.mark.real_media
def test_generated_sound_reaches_export_only_in_its_approved_window(tmp_path, media_paths):
    ffmpeg, ffprobe = media_paths
    source = tmp_path / "fictitious-silent-source.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:size=320x180:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    root = tmp_path / "library"
    preparation.prepare_sfx(root, write=True)
    context = EditingContext.model_validate(
        {
            "video_id": uuid4(),
            "source_duration_us": 2_000_000,
            "start_us": 0,
            "end_us": 2_000_000,
            "word_timestamps_complete": True,
            "segments": [
                {
                    "start_us": 500_000,
                    "end_us": 1_500_000,
                    "text": "Importante",
                    "words": [
                        {
                            "text": "Importante",
                            "start_us": 500_000,
                            "end_us": 1_000_000,
                            "timestamp_source": "asr_word",
                        }
                    ],
                }
            ],
        }
    )
    options = EditingOptions(
        category="educational", captions=False, caption_emphasis=False, sound_effects=True
    )
    plan = AIEditingDirector().plan(context, options)
    compiled = compile_edit(plan, context, options, library=LocalSoundLibrary(root))
    assert len(compiled.sounds) == 1
    assert compiled.sounds[0].start_us == 500_000
    assert compiled.sounds[0].end_us == 740_000
    runner = FFmpegRunner(ffmpeg, ffprobe, 60)
    output = ClipRenderer(runner).render_clip(
        source,
        tmp_path / "fictitious-with-accent.mp4",
        start_us=0,
        end_us=2_000_000,
        crop={"mode": "fit"},
        effects=compiled.effects,
        sounds=compiled.sounds,
    )
    assert ReviewerAgent().review_render(compiled, output, expected_audio=True).status == "approved"
    decoded = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-i",
            output["path"],
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    samples = struct.unpack(f"<{len(decoded) // 4}f", decoded)
    assert len(samples) >= 96_000
    active = samples[26_400:31_200]  # 550–650 ms: inside the actual accent.
    assert max(abs(value) for value in active) > 0.006
    assert math.sqrt(sum(value * value for value in active) / len(active)) > 0.001
    assert max(abs(value) for value in samples) < 0.025
    assert max(abs(value) for value in samples[:19_200]) < 0.0001
    assert max(abs(value) for value in samples[48_000:96_000]) < 0.0001
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    assert LocalSoundLibrary(root).resolve("soft_impact") is not None
