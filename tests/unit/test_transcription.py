import hashlib
import io
import json
import subprocess
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import prepare_asr
from workers.rendering.media import MediaAbort
from workers.transcription import FasterWhisperTranscriber, TranscriptionError, runner
from workers.transcription import model as model_module
from workers.transcription import transcriber as transcriber_module
from workers.transcription.normalize import normalize_transcription


def word(start=0.0, end=1.0, text=" fictional", probability=0.8):
    return SimpleNamespace(start=start, end=end, word=text, probability=probability)


def segment(start=0.0, end=1.0, text="fictional", words=None):
    return SimpleNamespace(
        start=start,
        end=end,
        text=text,
        words=words,
        avg_logprob=-0.3,
        no_speech_prob=0.1,
    )


def normalize(segments, **overrides):
    arguments = dict(
        source_origin_us=0,
        source_duration_us=3_000_000,
        audio_duration_us=3_000_000,
        model={"id": "unit-fixture"},
    )
    return normalize_transcription(
        segments,
        SimpleNamespace(language="en", language_probability=0.7),
        **(arguments | overrides),
    )


def test_materializes_generator_and_maps_offset_without_fake_confidence():
    visited = []

    def lazy():
        visited.append(True)
        yield segment(words=[word()])

    output = normalize(lazy(), source_origin_us=500_000)
    assert visited == [True]
    assert output["segments"][0]["start_us"] == 500_000
    assert output["segments"][0]["words"][0]["end_us"] == 1_500_000
    assert output["segments"][0]["words"][0]["timestamp_source"] == "asr_word"
    assert output["segments"][0]["avg_logprob"] == -0.3
    assert output["quality"]["scores_are_calibrated_confidence"] is False
    assert "confidence" not in output["segments"][0]


def test_missing_word_alignment_preserves_segment_text_without_interpolation():
    output = normalize([segment(words=[word(start=None, end=None)])])
    assert output["segments"][0]["text"] == "fictional"
    assert output["segments"][0]["words"] == []
    assert output["quality"]["word_timestamps"] == "absent"
    assert output["quality"]["words_without_timestamps"] == 1


def test_partial_words_and_nullable_uncalibrated_probability():
    output = normalize([segment(words=[word(0, 0.5, probability=None), word(None, None)])])
    assert output["quality"]["word_timestamps"] == "partial"
    assert output["segments"][0]["words"][0]["probability"] is None


def test_negative_origin_clips_only_canonical_bounds_explicitly():
    output = normalize([segment(words=[word()])], source_origin_us=-500_000)
    assert output["segments"][0]["start_us"] == 0
    assert output["segments"][0]["end_us"] == 500_000
    assert output["segments"][0]["words"][0]["start_us"] == 0
    assert output["quality"]["canonical_boundary_clipping"] == 2
    assert output["quality"]["segment_text_may_include_clipped_audio"] is True


def test_segment_fully_outside_video_is_discarded_and_flagged():
    output = normalize([segment(words=[word()])], source_origin_us=4_000_000)
    assert output["status"] == "NO_SPEECH"
    assert output["segments"] == []
    assert output["quality"]["dropped_segments_outside_video"] == 1


def test_only_small_alignment_overlap_is_adjusted():
    output = normalize(
        [
            segment(words=[word()]),
            segment(0.99, 2.0, "example", [word(0.99, 2.0, " example")]),
        ]
    )
    assert output["segments"][1]["start_us"] == 1_000_000
    assert output["segments"][1]["words"][0]["start_us"] == 1_000_000
    assert output["quality"]["tolerance_adjustments"] == 2


@pytest.mark.parametrize("start,end", [(1.0, 0.0), (-0.021, 1.0), (0, 3.021), (float("nan"), 1.0)])
def test_invalid_intervals_are_rejected(start, end):
    with pytest.raises(TranscriptionError, match="transcrição") as failure:
        normalize([segment(start, end)])
    assert failure.value.code == "ASR_TIMESTAMPS_INVALID"


def test_large_overlap_is_not_hidden_by_clamping():
    with pytest.raises(TranscriptionError) as failure:
        normalize([segment(), segment(0.95, 2.0)])
    assert failure.value.code == "ASR_TIMESTAMPS_INVALID"


def test_no_speech_and_forced_language_have_no_invented_detection_probability():
    output = normalize([])
    assert (output["status"], output["language"], output["language_probability"]) == (
        "NO_SPEECH",
        None,
        None,
    )
    forced = normalize([segment()], requested_language="pt")
    assert forced["language"] == "pt" and forced["language_probability"] is None


def test_nonfinite_scores_are_nullable_json_values():
    raw = segment(words=[word(probability=float("nan"))])
    raw.avg_logprob, raw.no_speech_prob = float("inf"), 1.01
    output = normalize([raw])
    assert output["segments"][0]["avg_logprob"] is None
    assert output["segments"][0]["no_speech_prob"] is None
    assert output["segments"][0]["words"][0]["probability"] is None
    json.dumps(output, allow_nan=False)


def test_output_size_is_bounded():
    with pytest.raises(TranscriptionError) as failure:
        normalize([segment(text="x" * 32769)])
    assert failure.value.code == "ASR_OUTPUT_LIMIT"


def wav_file(path: Path, *, seconds=1, rate=16000):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(bytes(seconds * rate * 2))
    return path


def test_runner_uses_verified_local_cpu_int8_and_word_timestamps(tmp_path, monkeypatch):
    seen = {}
    audio = wav_file(tmp_path / "audio.wav")
    monkeypatch.setattr(runner, "verify_model", lambda path: {"id": "unit-fixture"})
    monkeypatch.setattr(runner.importlib.metadata, "version", lambda name: "unit-fixture")
    monkeypatch.setattr(runner, "_emit", lambda value: None)

    class Provider:
        def __init__(self, path, **options):
            seen["load"] = options

        def transcribe(self, path, **options):
            seen["transcribe"] = options
            return iter([segment(words=[word()])]), SimpleNamespace(
                language="en", language_probability=0.8
            )

    output = runner.infer(
        {
            "model_dir": str(tmp_path),
            "audio": str(audio),
            "source_origin_us": 0,
            "source_duration_us": 1_000_000,
            "language": None,
            "cpu_threads": 2,
        },
        model_factory=Provider,
    )
    assert seen["load"] == {
        "device": "cpu",
        "compute_type": "int8",
        "cpu_threads": 2,
        "num_workers": 1,
        "local_files_only": True,
    }
    assert seen["transcribe"]["word_timestamps"] is True
    assert seen["transcribe"]["vad_filter"] is True
    assert output["status"] == "COMPLETED"


def test_audio_contract_rejects_other_sample_rates(tmp_path):
    with pytest.raises(TranscriptionError) as failure:
        runner.audio_duration_us(wav_file(tmp_path / "wrong.wav", rate=22050))
    assert failure.value.code == "ASR_AUDIO_INVALID"


def fake_pinned_files(monkeypatch):
    content = {name: name.encode("ascii") for name in model_module.PINNED_FILES}
    pinned = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in content.items()}
    monkeypatch.setattr(model_module, "PINNED_FILES", pinned)
    monkeypatch.setattr(prepare_asr, "PINNED_FILES", pinned)
    return content


def test_explicit_prepare_has_no_auth_header_and_verifies_all_hashes(tmp_path, monkeypatch):
    content = fake_pinned_files(monkeypatch)
    monkeypatch.setenv("HF_TOKEN", "unit-secret-never-sent")
    requested = []

    def download(request, **options):
        assert not request.has_header("Authorization")
        requested.append(request.full_url)
        name = (
            "LICENSE.openai-whisper"
            if request.full_url == model_module.LICENSE_URL
            else request.full_url.rsplit("/", 1)[1]
        )
        return io.BytesIO(content[name])

    monkeypatch.setattr(prepare_asr, "urlopen", download)
    target = tmp_path / "new-model"
    prepare_asr.prepare(target)
    assert len(requested) == len(content)
    assert model_module.verify_model(target)["revision"] == model_module.MODEL_REVISION
    (target / "model.bin").write_bytes(b"tampered")
    with pytest.raises(TranscriptionError) as failure:
        model_module.verify_model(target)
    assert failure.value.code == "ASR_MODEL_INVALID"


def test_prepare_preserves_existing_destination_without_network(tmp_path, monkeypatch):
    marker = tmp_path / "existing.txt"
    marker.write_text("preserve", encoding="utf-8")
    monkeypatch.setattr(
        prepare_asr, "urlopen", lambda *args, **kwargs: pytest.fail("Network must not run")
    )
    with pytest.raises(TranscriptionError) as failure:
        prepare_asr.prepare(tmp_path)
    assert failure.value.code == "ASR_MODEL_EXISTS"
    assert marker.read_text(encoding="utf-8") == "preserve"


def test_bad_download_hash_retains_partial_and_omits_private_errors(tmp_path, monkeypatch):
    fake_pinned_files(monkeypatch)
    monkeypatch.setattr(prepare_asr, "urlopen", lambda *args, **kwargs: io.BytesIO(b"bad"))
    target = tmp_path / "partial"
    with pytest.raises(TranscriptionError) as failure:
        prepare_asr.prepare(target)
    assert failure.value.code == "ASR_MODEL_DOWNLOAD"
    assert (target / "model.bin").read_bytes() == b"bad"
    assert not (target / "manifest.json").exists()


def test_child_environment_omits_tokens_and_enforces_offline(monkeypatch):
    monkeypatch.setenv("STUDIO_DATABASE_URL", "fixture-private-database")
    monkeypatch.setenv("HF_TOKEN", "fixture-private-token")
    environment = transcriber_module._child_environment()
    assert "STUDIO_DATABASE_URL" not in environment and "HF_TOKEN" not in environment
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["HF_HUB_DISABLE_IMPLICIT_TOKEN"] == "1"
    assert environment["HF_HUB_DISABLE_TELEMETRY"] == "1"


def isolated_child(monkeypatch, program):
    original_popen, processes = subprocess.Popen, []

    def launch(arguments, **options):
        process = original_popen([sys.executable, "-B", "-c", program], **options)
        processes.append(process)
        return process

    monkeypatch.setattr(transcriber_module.subprocess, "Popen", launch)
    return processes


def test_timeout_stops_own_real_subprocess(tmp_path, monkeypatch):
    processes = isolated_child(monkeypatch, "import time;time.sleep(60)")
    audio = wav_file(tmp_path / "audio.wav")
    before = time.monotonic()
    with pytest.raises(TranscriptionError) as failure:
        FasterWhisperTranscriber(tmp_path, timeout_seconds=0.3).transcribe(
            audio, source_duration_us=1_000_000
        )
    assert failure.value.code == "ASR_TIMEOUT"
    assert time.monotonic() - before < 5
    assert processes[0].poll() is not None


def test_lease_abort_stops_own_real_subprocess_and_propagates(tmp_path, monkeypatch):
    processes = isolated_child(monkeypatch, "import time;time.sleep(60)")

    def abort(event):
        raise MediaAbort("LEASE_LOST", "Tentativa substituída.")

    with pytest.raises(MediaAbort) as failure:
        FasterWhisperTranscriber(tmp_path).transcribe(
            wav_file(tmp_path / "audio.wav"),
            source_duration_us=1_000_000,
            progress=abort,
        )
    assert failure.value.code == "LEASE_LOST"
    assert processes[0].poll() is not None


@pytest.mark.parametrize("payload", ["[]", '{"type":"error","code":"private-token/path"}'])
def test_subprocess_protocol_errors_are_sanitized(tmp_path, monkeypatch, payload):
    isolated_child(monkeypatch, f"import sys;sys.stdin.readline();print({payload!r},flush=True)")
    with pytest.raises(TranscriptionError) as failure:
        FasterWhisperTranscriber(tmp_path).transcribe(
            wav_file(tmp_path / "audio.wav"), source_duration_us=1_000_000
        )
    assert failure.value.code in {"ASR_PROTOCOL_INVALID", "ASR_INFERENCE_FAILED"}
    assert "private-token" not in str(failure.value)


def test_subprocess_output_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(transcriber_module, "MAX_OUTPUT_BYTES", 128)
    isolated_child(monkeypatch, "import sys;sys.stdin.readline();print('x'*256,flush=True)")
    with pytest.raises(TranscriptionError) as failure:
        FasterWhisperTranscriber(tmp_path).transcribe(
            wav_file(tmp_path / "audio.wav"), source_duration_us=1_000_000
        )
    assert failure.value.code == "ASR_OUTPUT_LIMIT"


def test_invalid_request_does_not_launch_subprocess(tmp_path, monkeypatch):
    monkeypatch.setattr(
        transcriber_module.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("Process must not launch"),
    )
    with pytest.raises(TranscriptionError) as failure:
        FasterWhisperTranscriber(tmp_path).transcribe(
            tmp_path / "missing.wav", source_duration_us=True
        )
    assert failure.value.code == "ASR_REQUEST_INVALID"
