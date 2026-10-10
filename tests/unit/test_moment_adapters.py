"""Optional adapters refuse unverified models and never invent successful inference."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from workers.ai_editor.moment_vision import MomentVisionAdapter, PinnedVisionProvider
from workers.llm import LLMError
from workers.rendering.rife_replay import prepare_rife_replay


def vision_settings(**overrides):
    return SimpleNamespace(
        **{
            "moment_vision_enabled": True,
            "moment_vision_model": "approved-vision:local",
            "moment_vision_model_sha256": "a" * 64,
            "moment_vision_timeout_seconds": 10,
            "advanced_gpu_enabled": True,
            "ollama_url": "http://127.0.0.1:11434",
            **overrides,
        }
    )


@pytest.mark.parametrize(
    ("overrides", "images", "gpu", "expected"),
    [
        ({"moment_vision_enabled": False}, (), True, "DISABLED"),
        (
            {"moment_vision_model_sha256": None},
            (b"frame",),
            True,
            "LOCAL_VISION_MODEL_AND_HASH_REQUIRED",
        ),
        ({}, (), True, "NO_SAMPLED_FRAMES"),
        ({"advanced_gpu_enabled": False}, (b"frame",), True, "GPU_DISABLED"),
        ({}, (b"frame",), False, "GPU_UNAVAILABLE_NO_CHANGE"),
    ],
)
def test_disabled_or_missing_vision_never_constructs_a_provider(overrides, images, gpu, expected):
    def forbidden(*args, **kwargs):
        pytest.fail("Unavailable vision must not invoke an inference provider")

    result = MomentVisionAdapter(
        vision_settings(**overrides),
        gpu_probe=lambda: {"available": gpu},
        provider_factory=forbidden,
    ).suggest(images=images)
    assert not result["applied"] and result["code"] == expected and result["direction"] is None


def test_vision_accepts_only_grounded_owned_suggestions_and_preserves_atomic_fallback():
    owned = str(uuid4())
    response = {
        "title": "Momento importante",
        "reaction": "smile",
        "broll_artifact_id": owned,
        "frame_indices": [0],
    }

    class Provider:
        vision_status = "selected_frames"

        def __init__(self, *args, **kwargs):
            pass

        def generate_visual_structured_output(self, request, **kwargs):
            assert request["broll_artifact_ids"] == [owned]
            assert request["frame_count"] == 1
            assert kwargs["images"] == (b"sample",)
            return response

    adapter = MomentVisionAdapter(
        vision_settings(), gpu_probe=lambda: {"available": True}, provider_factory=Provider
    )
    arguments = {
        "images": (b"sample",),
        "catalog": (SimpleNamespace(artifact_id=owned),),
        "transcript_text": "Este momento importante ajuda a aprender.",
    }
    accepted = adapter.suggest(**arguments)
    assert accepted["applied"] and accepted["direction"]["broll_artifact_id"] == owned
    for invalid in (
        {"title": "Fique milionário agora"},
        {"broll_artifact_id": str(uuid4())},
        {"frame_indices": [1]},
        {"frame_indices": [0, 0]},
        {"command": "download something"},
    ):
        original = dict(response)
        response.update(invalid)
        rejected = adapter.suggest(**arguments)
        assert not rejected["applied"] and rejected["direction"] is None
        response.clear()
        response.update(original)
    Provider.vision_status = "text_features"
    assert not adapter.suggest(**arguments)["applied"]


def test_vision_refuses_hash_mismatch_and_missing_capability_before_inference():
    provider = PinnedVisionProvider("http://127.0.0.1:11434", "a" * 64)

    async def metadata_only(client, path, body, **kwargs):
        assert path == "/api/tags"
        return {"models": [{"name": "approved-vision:local", "digest": "b" * 64}]}

    provider._json = metadata_only
    with pytest.raises(LLMError) as rejected:
        asyncio.run(provider._protocol(None, {}, "approved-vision:local"))
    assert rejected.value.code == "VISION_MODEL_UNATTESTED"
    with pytest.raises(LLMError) as rejected:
        asyncio.run(
            provider._vision_model(None, "approved-vision:local", {"capabilities": ["completion"]})
        )
    assert rejected.value.code == "VISION_CAPABILITY_REQUIRED"


def test_rife_disabled_and_large_exports_do_not_extract_frames(monkeypatch, tmp_path):
    from workers.advanced.interpolation import RifeInterpolation
    from workers.rendering.media import MediaProbe

    settings = SimpleNamespace(rife_enabled=False, advanced_video_timeout_seconds=10)
    runner = SimpleNamespace(
        _run=lambda *args, **kwargs: pytest.fail("No frame extraction expected")
    )
    span = {"base_start_us": 0, "base_end_us": 500_000}
    assert (
        prepare_rife_replay(tmp_path / "nonexistent.mp4", span, tmp_path, runner, settings)[1][
            "code"
        ]
        == "EXISTING_RIFE_DISABLED"
    )
    monkeypatch.setattr(RifeInterpolation, "readiness", lambda self: "ready")
    monkeypatch.setattr(MediaProbe, "inspect", lambda self, source: {"width": 1080, "height": 1920})
    result, report = prepare_rife_replay(
        tmp_path / "nonexistent.mp4", span, tmp_path, runner, settings
    )
    assert (
        result is None and report["code"] == "RIFE_FRAME_CONTRACT_640PX_ORIGINAL_FRAMES_PRESERVED"
    )


@pytest.mark.parametrize("scene_cut", [False, True])
def test_rife_midpoints_preserve_scene_cuts_and_report_only_actual_adapter_calls(
    monkeypatch, tmp_path, scene_cut
):
    from workers.advanced.interpolation import RifeInterpolation
    from workers.rendering.media import MediaProbe

    settings = SimpleNamespace(advanced_video_timeout_seconds=120)
    midpoint_calls = []

    def extract(arguments, **kwargs):
        pattern = arguments[-1]
        for index, color in enumerate(("black", "white" if scene_cut else "black", "black"), 1):
            Image.new("RGB", (64, 64), color).save(pattern.replace("%03d", f"{index:03d}"))

    def midpoint(self, first, second, destination, **kwargs):
        assert self.settings.advanced_video_timeout_seconds <= 5
        midpoint_calls.append((first, second))
        Image.new("RGB", (64, 64), "red").save(destination)
        return destination, {"applied": True}

    monkeypatch.setattr(RifeInterpolation, "readiness", lambda self: "ready")
    monkeypatch.setattr(RifeInterpolation, "midpoint", midpoint)
    monkeypatch.setattr(MediaProbe, "inspect", lambda self, source: {"width": 64, "height": 64})
    runner = SimpleNamespace(ffmpeg_path="ffmpeg", _run=extract, _remaining_timeout=lambda: 5)
    result, report = prepare_rife_replay(
        tmp_path / "fixture.mp4",
        {"base_start_us": 0, "base_end_us": 100_000},
        tmp_path,
        runner,
        settings,
    )
    assert len(midpoint_calls) == (0 if scene_cut else 2)
    assert report["applied"] is (not scene_cut)
    if scene_cut:
        assert result is None and report["scene_pairs_preserved"] == 2
    else:
        assert report["interpolated_midpoints"] == 2 and report["frame_count"] == 6
