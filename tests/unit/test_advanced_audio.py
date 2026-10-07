"""Audio contracts and failures; injected model outputs are explicitly simulated."""

import copy
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from backend.schemas.advanced_audio import SpeakerAnalysis, SpeakerTurn, VoiceEnhancementReport
from workers.advanced.audio import enhancement
from workers.advanced.audio.asr_benchmark import reference_errors
from workers.advanced.audio.diarization import (
    SpeakerAnalysisService,
    map_speakers_to_words,
    verify_model_pack,
)
from workers.advanced.audio.enhancement import VoiceEnhancementAgent, read_pcm, write_pcm_new
from workers.advanced.audio.pyannote_worker import anonymous_turns, run, validate_pipeline_config
from workers.advanced.audio.runtime import child_environment, file_digest, run_bounded


def pcm(directory, channels=2, frames=48007):
    t = np.arange(frames) / 48000
    signal = (np.sin(2 * np.pi * 220 * t) * 7000).astype("<i2")
    samples = np.column_stack([signal] * channels)
    path = directory / "generated-fictitious-voice.wav"
    write_pcm_new(path, samples)
    return path, samples


def fake_pack(directory):
    directory.mkdir()
    contents = b"pipeline: simulated fixture only\n"
    (directory / "config.yaml").write_bytes(contents)
    manifest = {"version": 1, "provider": "pyannote-community-1", "license": "CC-BY-4.0",
                "files": [{"path": "config.yaml", "bytes": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}]}
    path = directory / "studio-audio-manifest.json"
    path.write_text(json.dumps(manifest))
    return directory, file_digest(path)


def analysis(turns=None):
    return SpeakerAnalysis(available=True, provider="pyannote_local", source_start_us=1_000_000,
        source_end_us=4_000_000, model_sha256="a" * 64,
        turns=turns or [SpeakerTurn(start_us=1_000_000, end_us=2_000_000, speaker="speaker_00"),
                       SpeakerTurn(start_us=2_000_000, end_us=4_000_000, speaker="speaker_01")])


@pytest.mark.parametrize("options,reason", [({}, "disabled"), ({"enabled": True}, "offline_guard_required"),
    ({"enabled": True, "offline_verified": True}, "model_or_binary_unverified")])
def test_voice_fallback_preserves_source_and_creates_no_output(tmp_path, options, reason):
    source, samples = pcm(tmp_path)
    before = source.read_bytes()
    output, report = VoiceEnhancementAgent(**options).enhance(source, tmp_path / "new.wav", work_directory=tmp_path, speech_present=True)
    assert output is None and report.reason == reason and not report.applied
    assert source.read_bytes() == before and np.array_equal(read_pcm(source), samples)
    assert not (tmp_path / "new.wav").exists()


@pytest.mark.parametrize("speech,manual,reason", [(False, False, "speech_evidence_required"), (True, True, "manual_audio_preserved")])
def test_voice_manual_and_no_speech_priority(tmp_path, monkeypatch, speech, manual, reason):
    source, _ = pcm(tmp_path)
    agent = VoiceEnhancementAgent(enabled=True, offline_verified=True)
    monkeypatch.setattr(agent, "readiness", lambda: "ready")
    output, report = agent.enhance(source, tmp_path / "new.wav", work_directory=tmp_path, speech_present=speech, manual_audio=manual)
    assert output is None and report.reason == reason


@pytest.mark.parametrize("target", ["source", "existing"])
def test_no_overwrite(tmp_path, target):
    source, _ = pcm(tmp_path)
    output = source if target == "source" else tmp_path / "existing.wav"
    if output != source:
        output.write_bytes(b"preserve me")
    before = output.read_bytes()
    with pytest.raises(ValueError):
        VoiceEnhancementAgent().enhance(source, output, work_directory=tmp_path)
    assert output.read_bytes() == before


def test_compensation_flush_and_exact_samples_simulated(tmp_path, monkeypatch):
    source, original = pcm(tmp_path, frames=48007)
    before = file_digest(source)
    agent = VoiceEnhancementAgent(enabled=True, offline_verified=True, model_sha256=enhancement.MODEL_SHA256,
        binary_sha256=enhancement.WINDOWS_BINARY_SHA256, binary_path="fake", model_path="fake")
    monkeypatch.setattr(agent, "readiness", lambda: "ready")

    def fake_process(command, **kwargs):
        assert command[command.index("--atten-lim-db") + 1] == "12"
        assert "--compensate-delay" in command and "--pf" not in command
        padded = read_pcm(command[-1], max_frames=len(original) + 2000)
        assert len(padded) % 480 == 0
        assert np.array_equal(padded[:len(original)], original)
        assert not padded[len(original):].any()
        # Simulate the model's compensated output with tail padding retained.
        count = len(padded) - enhancement.DELAY_SAMPLES
        result = (padded[:count].astype(np.float64) * 0.8).astype("<i2")
        write_pcm_new(kwargs["output_path"], result)
        return "completed", {"simulated": True}

    monkeypatch.setattr(enhancement, "run_bounded", fake_process)
    result, report = agent.enhance(source, tmp_path / "new.wav", work_directory=tmp_path, speech_present=True)
    output = read_pcm(result)
    assert output.shape == original.shape and report.applied and report.delay_compensated
    assert file_digest(source) == before
    assert report.output_sha256 == file_digest(result)


def test_cancellation_propagates_before_any_model_or_output(tmp_path):
    source, _ = pcm(tmp_path)
    class LeaseLost(Exception):
        pass
    def check():
        raise LeaseLost()
    with pytest.raises(LeaseLost):
        VoiceEnhancementAgent().enhance(source, tmp_path / "new.wav", work_directory=tmp_path, check=check)
    assert not (tmp_path / "new.wav").exists()


def test_environment_does_not_forward_credentials(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "fictional-token")
    monkeypatch.setenv("STUDIO_LOCAL_API_TOKEN", "fictional-token")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fictional-key")
    environment = child_environment()
    assert not {"HF_TOKEN", "STUDIO_LOCAL_API_TOKEN", "AWS_SECRET_ACCESS_KEY"} & environment.keys()
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["PYANNOTE_METRICS_ENABLED"] == "0"


def test_model_pack_integrity_and_unlisted_files(tmp_path):
    directory, digest = fake_pack(tmp_path / "local-pack")
    assert verify_model_pack(directory, digest) == directory
    (directory / "extra.ckpt").write_bytes(b"unlisted")
    with pytest.raises(ValueError):
        verify_model_pack(directory, digest)


def test_model_pack_changed_config_rejected(tmp_path):
    directory, digest = fake_pack(tmp_path / "local-pack")
    (directory / "config.yaml").write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        verify_model_pack(directory, digest)


def test_pending_pyannote_does_not_import_or_download(tmp_path, monkeypatch):
    source, _ = pcm(tmp_path)
    monkeypatch.setitem(sys.modules, "pyannote.audio", None)
    service = SpeakerAnalysisService(enabled=True, offline_verified=True)
    report = service.analyze(source, source_start_us=12345, work_directory=tmp_path)
    assert not report.available and not report.turns
    assert report.warnings == ["PYANNOTE_LOCAL_WEIGHTS_REQUIRED"]
    assert report.source_start_us == 12345


def test_anonymous_labels_canonical_times_simulated():
    annotation = SimpleNamespace(itertracks=lambda **_kw: [
        (SimpleNamespace(start=0.4, end=0.8), None, "person-like-model-label-B"),
        (SimpleNamespace(start=0, end=0.3), None, "person-like-model-label-A"),
        (SimpleNamespace(start=0.9, end=1), None, "person-like-model-label-A")])
    turns = anonymous_turns(annotation, 1_000_000, 2_000_000)
    assert [(t.start_us, t.end_us, t.speaker) for t in turns] == [
        (1_000_000, 1_300_000, "speaker_00"), (1_400_000, 1_800_000, "speaker_01"),
        (1_900_000, 2_000_000, "speaker_00")]


def test_local_worker_contract_explicitly_simulated(tmp_path):
    directory, digest = fake_pack(tmp_path / "local-pack")
    source, samples = pcm(tmp_path, frames=48000)
    annotation = SimpleNamespace(itertracks=lambda **_kw: [(SimpleNamespace(start=0, end=0.8), None, "arbitrary-original-label")])
    request = dict(model_directory=str(directory), model_manifest_sha256=digest, source=str(source),
                   source_sha256=file_digest(source), source_start_us=3_000_000, source_end_us=4_000_000)
    def factory(pack):
        assert pack == directory
        def call(received):
            assert np.array_equal(received, samples)
            return SimpleNamespace(exclusive_speaker_diarization=annotation)
        return call
    report = run(request, pipeline_factory=factory)
    assert report.available and report.turns[0].speaker == "speaker_00"
    assert not report.identity_available and not report.face_voice_association_available
    assert file_digest(source) == request["source_sha256"]


def test_word_mapping_does_not_mutate_transcript_or_guess_boundary():
    segments = [{"words": [{"start_us": 1_100_000, "end_us": 1_900_000, "text": "fictícia"},
                            {"start_us": 1_900_000, "end_us": 2_100_000, "text": "fronteira"},
                            {"start_us": 2_200_000, "end_us": 2_400_000, "text": "voz"}]}]
    before = copy.deepcopy(segments)
    result = map_speakers_to_words(analysis(), segments)
    assert result == [{"segment_index": 0, "word_index": 0, "speaker": "speaker_00"},
                      {"segment_index": 0, "word_index": 2, "speaker": "speaker_01"}]
    assert segments == before


@pytest.mark.parametrize("turn", [dict(start_us=0, end_us=1, speaker="speaker_00"),
    dict(start_us=1_000_000, end_us=2_000_000, speaker="ExamplePerson"),
    dict(start_us=1_000_000, end_us=1_000_000, speaker="speaker_00")])
def test_invalid_speaker_evidence_rejected(turn):
    with pytest.raises(ValidationError):
        SpeakerAnalysis(available=True, provider="pyannote_local", source_start_us=1_000_000,
                        source_end_us=2_000_000, model_sha256="a" * 64, turns=[turn])


def test_successful_enhancement_cannot_be_claimed_without_provenance():
    with pytest.raises(ValidationError):
        VoiceEnhancementReport(applied=True, provider="deepfilter_rust", reason="applied",
            source_sha256="a" * 64, channels=2, frames=48000, input_rms=0.1)


def test_timeout_kills_only_own_child_real_process(tmp_path):
    pytest.importorskip("psutil")
    status, measurements = run_bounded([sys.executable, "-c", "import time;time.sleep(10)"],
                                       directory=tmp_path, timeout_seconds=0.15)
    assert status == "timeout" and measurements["elapsed_seconds"] < 2


def test_source_digest_rejects_relative_and_changed_sha(tmp_path):
    with pytest.raises(ValueError):
        file_digest(Path("relative.wav"))
    source, _ = pcm(tmp_path)
    assert file_digest(source) != "a" * 64


@pytest.mark.parametrize("reference,hypothesis,wer", [("Olá, mundo!", "olá mundo", 0),
    ("voz limpa aqui", "voz aqui", 1 / 3), ("voz limpa", "voz muito limpa", 0.5)])
def test_asr_reference_metrics(reference, hypothesis, wer):
    assert reference_errors(reference, hypothesis)["word_error_rate"] == pytest.approx(wer)


def test_asr_empty_reference_is_not_zero_error():
    with pytest.raises(ValueError):
        reference_errors("", "qualquer")


@pytest.mark.parametrize("config", ["pipeline:\n  name: os.system\n",
    "pipeline:\n  name: pyannote.audio.pipelines.SpeakerDiarization\n  params:\n    segmentation: pyannote/remote\n",
    "pipeline:\n  name: pyannote.audio.pipelines.SpeakerDiarization\npreprocessors: {}\n"])
def test_pipeline_config_rejects_arbitrary_code_and_hub_models(tmp_path, config):
    (tmp_path / "config.yaml").write_text(config)
    with pytest.raises(ValueError):
        validate_pipeline_config(tmp_path)


def test_original_local_subfolder_convention_is_supported(tmp_path):
    for name in ("segmentation", "embedding", "plda"):
        (tmp_path / name).mkdir()
    (tmp_path / "config.yaml").write_text("pipeline:\n  name: pyannote.audio.pipelines.SpeakerDiarization\n  params:\n    segmentation: $model/segmentation\n    embedding: $model/embedding\n    plda: $model/plda\n")
    assert validate_pipeline_config(tmp_path)["pipeline"]["name"] == "pyannote.audio.pipelines.SpeakerDiarization"
