import wave

import numpy as np
import pytest
import test_clips_real as real

from workers.assets.media import normalize_asset

pytestmark = pytest.mark.real_media
runner = real.runner


def test_local_owned_wav_is_normalized_without_network(runner, tmp_path, settings):
    settings.ffmpeg_path, settings.ffprobe_path = runner.ffmpeg_path, runner.ffprobe_path
    source = tmp_path / "owned.wav"
    with wave.open(str(source), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(
            (np.sin(np.arange(8000) * 2 * np.pi * 440 / 16000) * 4000).astype("<i2").tobytes()
        )
    workspace = tmp_path / "normalized"
    workspace.mkdir()
    path, metadata = normalize_asset(
        source.read_bytes(),
        {
            "id": "fictitious",
            "provider": "local",
            "kind": "sound",
            "topic": "click",
            "license": "owned",
            "author": "Local authorized library",
            "origin": "local-authorized",
            "license_url": "",
            "authorization_declared": True,
            "attribution": "Owned test sound",
        },
        workspace,
        settings,
    )
    with wave.open(str(path), "rb") as stream:
        assert stream.getframerate() == 48000 and stream.getnchannels() == 1
        assert stream.getnframes() == 24000
    assert metadata["license"] == "owned" and metadata["normalization"] == "asset-normalization-v1"
