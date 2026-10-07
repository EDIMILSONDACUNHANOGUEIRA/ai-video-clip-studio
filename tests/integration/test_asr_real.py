"""Opt-in ASR on explicitly supplied local, authorized synthetic speech only."""

import hashlib
import os
import wave
from pathlib import Path

import pytest

from workers.transcription import FasterWhisperTranscriber
from workers.transcription.runner import audio_duration_us

pytestmark = pytest.mark.asr_real


@pytest.fixture
def local_asr_paths():
    model = os.environ.get("STUDIO_TEST_ASR_MODEL_DIR")
    audio = os.environ.get("STUDIO_TEST_ASR_AUDIO_PATH")
    if not model or not audio:
        pytest.skip("ASR real exige modelo preparado e fala fictícia local explícitos.")
    if not Path(model).is_dir() or not Path(audio).is_file():
        pytest.fail("Os caminhos locais de teste ASR não estão disponíveis.", pytrace=False)
    return Path(model), Path(audio)


def test_real_local_cpu_asr_has_actual_words_canonical_offset_and_preserved_source(local_asr_paths):
    model, audio = local_asr_paths
    before = hashlib.sha256(audio.read_bytes()).hexdigest()
    duration = audio_duration_us(audio)
    output = FasterWhisperTranscriber(model, timeout_seconds=180).transcribe(
        audio,
        source_origin_us=500_000,
        source_duration_us=duration + 500_000,
    )
    assert output["status"] == "COMPLETED" and output["text"]
    assert output["model"]["config"]["device"] == "cpu"
    assert output["model"]["config"]["compute_type"] == "int8"
    words = [word for segment in output["segments"] for word in segment["words"]]
    assert words and all(word["timestamp_source"] == "asr_word" for word in words)
    assert 500_000 <= words[0]["start_us"]
    assert all(0 <= word["start_us"] < word["end_us"] <= duration + 500_000 for word in words)
    assert all(
        left["end_us"] <= right["start_us"] for left, right in zip(words, words[1:], strict=False)
    )
    assert hashlib.sha256(audio.read_bytes()).hexdigest() == before


def test_real_local_asr_silence_returns_no_speech(local_asr_paths, tmp_path):
    model, _ = local_asr_paths
    silence = tmp_path / "synthetic-silence.wav"
    with wave.open(str(silence), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(bytes(16000 * 2 * 3))
    result = FasterWhisperTranscriber(model, timeout_seconds=180).transcribe(
        silence,
        source_duration_us=3_000_000,
    )
    assert result["status"] == "NO_SPEECH"
    assert result["text"] == "" and result["segments"] == []
    assert result["language_probability"] is None
