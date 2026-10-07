"""Bounded frame contracts. Model subprocess responses here are simulated."""

import json
import struct
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from backend.schemas.advanced_restoration import RestorationReport
from workers.advanced import restoration
from workers.advanced.audio.runtime import file_digest
from workers.advanced.restoration import MODEL_SHA256, RealESRGANOffline, RealESRGANRestoration


def frame(directory, name="fictional-frame.png", width=32, height=32):
    image = np.zeros((height, width, 3), dtype=np.uint8)
    image[:, :, 0] = np.arange(width, dtype=np.uint8)
    image[:, :, 1] = np.arange(height, dtype=np.uint8)[:, None]
    image[:, :, 2] = 180
    path = directory / name
    restoration.png_new(path, image)
    return path, image


def simulated_agent(monkeypatch, mutate=None):
    agent = RealESRGANOffline(enabled=True, offline_verified=True,
                              model_path="simulated-model", model_sha256=MODEL_SHA256)
    monkeypatch.setattr(agent, "readiness", lambda: "ready")

    def child(command, **options):
        assert options["timeout_seconds"] == 120
        assert options["rss_limit"] == 1536 * 1024**2
        request = json.loads(restoration.Path(command[-1]).read_bytes())
        image, digest = restoration.load_rgb(request["source"])
        restored = cv2.resize(image, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
        restoration.png_new(request["destination"], restored)
        report = RestorationReport(applied=True, provider="realesrgan_cpu", reason="applied",
            source_sha256=digest, output_sha256=file_digest(restoration.Path(request["destination"])),
            model_sha256=MODEL_SHA256, input_width=image.shape[1], input_height=image.shape[0],
            output_width=restored.shape[1], output_height=restored.shape[0]).model_dump(mode="json")
        if mutate:
            mutate(request, report)
        restoration.Path(request["report"]).write_text(json.dumps(report))
        return "completed", {"simulated": True}

    monkeypatch.setattr(restoration, "run_bounded", child)
    return agent


def test_settings_alias_and_timeout():
    assert RealESRGANRestoration is RealESRGANOffline
    agent = RealESRGANOffline.from_settings(SimpleNamespace())
    assert not agent.enabled and agent.timeout_seconds == 120 and agent.readiness() == "disabled"
    agent = RealESRGANOffline.from_settings(SimpleNamespace(realesrgan_enabled=True,
        advanced_offline_verified=True, realesrgan_model_path="missing", realesrgan_model_sha256=MODEL_SHA256,
        restoration_timeout_seconds=75))
    assert agent.timeout_seconds == 75 and agent.readiness() == "model_unverified"


@pytest.mark.parametrize("timeout", [0, -1, 121, True, float("inf"), float("nan"), "120"])
def test_invalid_timeout_rejected(timeout):
    with pytest.raises(ValueError):
        RealESRGANOffline(timeout_seconds=timeout)


@pytest.mark.parametrize("options,reason", [({}, "disabled"), ({"enabled": True}, "offline_guard_required"),
    ({"enabled": True, "offline_verified": True}, "model_unverified")])
def test_fallback_preserves_source_creates_no_output_or_attempt(tmp_path, options, reason):
    source, _ = frame(tmp_path)
    before = source.read_bytes()
    result, report = RealESRGANOffline(**options).enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert result is None and report.reason == reason and not report.applied
    assert source.read_bytes() == before and not (tmp_path / "new.png").exists()
    assert not list(tmp_path.glob("restore-*"))


def test_missing_runtime_is_unavailable_without_loading_model(monkeypatch):
    monkeypatch.setattr(restoration, "verified", lambda *args: "simulated-model")
    monkeypatch.setattr(restoration.importlib.util, "find_spec", lambda *args: None)
    agent = RealESRGANOffline(enabled=True, offline_verified=True, model_sha256=MODEL_SHA256)
    assert agent.readiness() == "runtime_unavailable"


@pytest.mark.parametrize("target", ["source", "existing"])
def test_no_overwrite(tmp_path, target):
    source, _ = frame(tmp_path)
    destination = source if target == "source" else tmp_path / "existing.png"
    if destination != source:
        destination.write_bytes(b"preserve existing evidence")
    before = destination.read_bytes()
    with pytest.raises(ValueError):
        RealESRGANOffline().enhance(source, destination, work_directory=tmp_path)
    assert destination.read_bytes() == before


def test_reject_oversize_header_before_decoder_allocation(tmp_path, monkeypatch):
    source, _ = frame(tmp_path)
    data = bytearray(source.read_bytes())
    data[16:24] = struct.pack(">II", 100000, 100000)
    oversized = tmp_path / "fictional-header-bomb.png"
    oversized.write_bytes(data)
    monkeypatch.setattr(cv2, "imdecode", lambda *_: pytest.fail("Decoder must not run"))
    with pytest.raises(ValueError, match="budget"):
        restoration.load_rgb(oversized)


@pytest.mark.parametrize("content", [b"GIF89a", b"\xff\xd8\xff\xe0\x00", b"\xff\xd8\xff\xe0\x00\x01"])
def test_unsupported_or_truncated_content_is_rejected(content):
    with pytest.raises(ValueError):
        restoration.header_dimensions(content)


def test_png_alpha_and_16bit_rejected(tmp_path):
    for image, name in [(np.zeros((32, 32, 4), dtype=np.uint8), "alpha.png"),
                        (np.zeros((32, 32, 3), dtype=np.uint16), "16bit.png")]:
        okay, content = cv2.imencode(".png", image)
        assert okay
        source = tmp_path / name
        source.write_bytes(content.tobytes())
        with pytest.raises(ValueError):
            restoration.load_rgb(source)


def test_rgb_jpeg_supported(tmp_path):
    source, image = frame(tmp_path)
    okay, content = cv2.imencode(".jpg", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    assert okay
    jpeg = tmp_path / "fictional-frame.jpg"
    jpeg.write_bytes(content.tobytes())
    decoded, digest = restoration.load_rgb(jpeg)
    assert decoded.shape == image.shape and digest == file_digest(jpeg)
    assert source.exists()


def test_linked_source_rejected_when_platform_supports_links(tmp_path):
    source, _ = frame(tmp_path)
    link = tmp_path / "linked-frame.png"
    try:
        link.symlink_to(source)
    except OSError:
        pytest.skip("Windows account cannot create symlinks")
    with pytest.raises(ValueError):
        RealESRGANOffline().enhance(link, tmp_path / "new.png", work_directory=tmp_path)
    assert source.exists() and not (tmp_path / "new.png").exists()


def test_verified_simulated_response_copies_exact_bytes_and_preserves_source(tmp_path, monkeypatch):
    source, original = frame(tmp_path)
    before = file_digest(source)
    agent = simulated_agent(monkeypatch)
    destination, report = agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert destination is not None and report.applied and report.output_sha256 == file_digest(destination)
    assert file_digest(source) == before
    assert cv2.imread(str(destination)).shape == (original.shape[0] * 4, original.shape[1] * 4, 3)
    assert not report.factual_detail_recovery_verified and not report.temporal_consistency_verified


@pytest.mark.parametrize("field", ["source_sha256", "model_sha256", "output_sha256"])
def test_forged_provenance_rejected(tmp_path, monkeypatch, field):
    source, _ = frame(tmp_path)
    agent = simulated_agent(monkeypatch, lambda request, report: report.update({field: "f" * 64}))
    destination, report = agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert destination is None and report.reason == "response_invalid" and not (tmp_path / "new.png").exists()
    assert list(tmp_path.glob("restore-*/output.png"))  # Failure evidence remains.


def test_nonimage_output_with_matching_hash_rejected(tmp_path, monkeypatch):
    source, _ = frame(tmp_path)
    def mutate(request, report):
        output = restoration.Path(request["destination"])
        output.write_bytes(b"simulated invalid image")
        report["output_sha256"] = file_digest(output)
    agent = simulated_agent(monkeypatch, mutate)
    destination, report = agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert destination is None and report.reason == "response_invalid" and not (tmp_path / "new.png").exists()


def test_changed_source_after_inference_rejected(tmp_path, monkeypatch):
    source, _ = frame(tmp_path)
    def mutate(request, report):
        # Deliberate test-only corruption of the fictional source.
        source.write_bytes(source.read_bytes() + b"changed")
    agent = simulated_agent(monkeypatch, mutate)
    destination, report = agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert destination is None and report.reason == "source_changed" and not (tmp_path / "new.png").exists()


@pytest.mark.parametrize("reason", ["timeout", "memory_limit", "memory_monitor_unavailable", "inference_failed"])
def test_child_failure_falls_back_preserving_source(tmp_path, monkeypatch, reason):
    source, _ = frame(tmp_path)
    before = file_digest(source)
    agent = simulated_agent(monkeypatch)
    monkeypatch.setattr(restoration, "run_bounded", lambda *args, **kwargs: (reason, {"simulated": True}))
    destination, report = agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path)
    assert destination is None and report.reason == reason and not report.applied
    assert file_digest(source) == before and not (tmp_path / "new.png").exists()


def test_cancellation_at_publish_propagates_even_for_valueerror(tmp_path, monkeypatch):
    source, _ = frame(tmp_path)
    agent = simulated_agent(monkeypatch)
    calls = 0
    class Cancelled(ValueError):
        pass
    def check():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Cancelled("fictitious lease lost")
    with pytest.raises(Cancelled):
        agent.enhance(source, tmp_path / "new.png", work_directory=tmp_path, check=check)
    assert not (tmp_path / "new.png").exists()


def test_actual_child_memory_ceiling_terminates_only_its_own_process(tmp_path):
    pytest.importorskip("psutil")
    reason, metrics = restoration.run_bounded(
        [sys.executable, "-c", "import time; allocation=bytearray(64*1024**2); time.sleep(10)"],
        directory=tmp_path, timeout_seconds=2, rss_limit=24 * 1024**2,
    )
    assert reason == "memory_limit" and metrics["peak_child_rss_bytes"] > 24 * 1024**2
    assert metrics["elapsed_seconds"] < 3


def test_schema_cannot_claim_factual_or_temporal_recovery():
    base = dict(reason="disabled", source_sha256="a" * 64, input_width=32, input_height=32)
    for extra in [{"factual_detail_recovery_verified": True}, {"temporal_consistency_verified": True},
                  {"provider": "realesrgan_cpu"}, {"reason": "applied"}, {"output_width": 128}]:
        with pytest.raises(ValidationError):
            RestorationReport(**(base | extra))
