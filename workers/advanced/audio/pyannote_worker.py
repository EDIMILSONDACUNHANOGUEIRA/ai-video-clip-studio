"""Dedicated local-only pyannote adapter. Never accepts terms or downloads weights."""

import json
import socket
import sys
from pathlib import Path

from backend.schemas.advanced_audio import SpeakerAnalysis, SpeakerTurn
from workers.advanced.audio.diarization import verify_model_pack
from workers.advanced.audio.enhancement import read_pcm
from workers.advanced.audio.runtime import file_digest


def anonymous_turns(annotation, start_us, end_us):
    raw = sorted(annotation.itertracks(yield_label=True), key=lambda item: (item[0].start, item[0].end))
    if len(raw) > 1000:
        raise ValueError("Speaker turns exceed bounds")
    labels, turns = {}, []
    for interval, _, label in raw:
        a, b = start_us + round(float(interval.start) * 1_000_000), start_us + round(float(interval.end) * 1_000_000)
        if not start_us <= a < b <= end_us:
            raise ValueError("Speaker turn outside original window")
        if label not in labels:
            if len(labels) >= 16:
                raise ValueError("Too many anonymous speakers")
            labels[label] = f"speaker_{len(labels):02d}"
        turns.append(SpeakerTurn(start_us=a, end_us=b, speaker=labels[label]))
    return turns


def validate_pipeline_config(directory):
    """Prevent local model configuration from selecting arbitrary Python classes."""
    import yaml
    path = directory / "config.yaml"
    if path.stat().st_size > 64 * 1024:
        raise ValueError("Pipeline config exceeds bounds")
    config = yaml.safe_load(path.read_bytes())
    if not isinstance(config, dict) or config.get("pipeline", {}).get("name") != "pyannote.audio.pipelines.SpeakerDiarization":
        raise ValueError("Unsupported speaker pipeline class")
    if "preprocessors" in config or config.get("device", "cpu") != "cpu":
        raise ValueError("Custom preprocessors/devices are unavailable")
    params = config["pipeline"].get("params", {})
    if not isinstance(params, dict) or any(key in params for key in ("token", "cache_dir")):
        raise ValueError("Pipeline may not contain credentials or external caches")
    # Community-1's original portable $model/subfolder convention is allowed;
    # expansion is handled by the official loader against this local directory.
    for name in ("segmentation", "embedding", "plda"):
        value = params.get(name)
        if not isinstance(value, str) or not value.startswith("$model/"):
            raise ValueError("Each speaker model must reference a local subfolder")
        relative = Path(value.removeprefix("$model/"))
        if relative.is_absolute() or ".." in relative.parts or ":" in str(relative) or "\\" in value or "@" in value:
            raise ValueError("Invalid local subfolder")
        target = directory / relative
        if not target.is_dir() or not target.resolve().is_relative_to(directory.resolve()):
            raise ValueError("Local speaker submodel missing")
    if params.get("legacy", False) is not False:
        raise ValueError("Exclusive diarization output required")
    return config


def run(request, *, pipeline_factory=None):
    """Injected factory is used only by explicitly simulated contract tests."""
    directory = verify_model_pack(request["model_directory"], request["model_manifest_sha256"])
    source = Path(request["source"])
    if file_digest(source, maximum=48_000 * 120 * 4 + 4096) != request["source_sha256"]:
        raise ValueError("Canonical voice checksum mismatch")
    samples = read_pcm(source)
    if pipeline_factory is None:
        validate_pipeline_config(directory)
        # Defense in depth: infrastructure still must enforce network=none/internal.
        def blocked(*_args, **_kwargs):
            raise OSError("Offline audio inference")
        socket.socket.connect = blocked
        socket.socket.connect_ex = blocked
        socket.create_connection = blocked
        import torch
        import torchaudio
        from pyannote.audio import Pipeline
        from pyannote.audio.telemetry import set_telemetry_metrics
        set_telemetry_metrics(False, save_choice_as_default=False)
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
        pipeline = Pipeline.from_pretrained(str(directory))
        if pipeline is None:
            raise ValueError("Local speaker pipeline unavailable")
        pipeline.to(torch.device("cpu"))
        pipeline.embedding_batch_size = 1
        pipeline.segmentation_batch_size = 1
        waveform = torch.from_numpy(samples.astype("float32").mean(axis=1) / 32768).unsqueeze(0)
        waveform = torchaudio.functional.resample(waveform, 48000, 16000)
        output = pipeline({"waveform": waveform, "sample_rate": 16000}, max_speakers=16)
    else:
        output = pipeline_factory(directory)(samples)
    annotation = getattr(output, "exclusive_speaker_diarization", None)
    if annotation is None:
        raise ValueError("Exclusive local diarization unavailable")
    turns = anonymous_turns(annotation, request["source_start_us"], request["source_end_us"])
    return SpeakerAnalysis(available=True, provider="pyannote_local",
        source_start_us=request["source_start_us"], source_end_us=request["source_end_us"],
        turns=turns, model_sha256=request["model_manifest_sha256"],
        warnings=["anonymous_labels_not_identity", "face_voice_association_unavailable", "diarization_requires_review"])


def main():
    try:
        path = Path(sys.argv[1])
        if path.stat().st_size > 8192:
            return 2
        request = json.loads(path.read_bytes())
        report = run(request)
        with Path(request["result"]).open("xb") as stream:
            stream.write(report.model_dump_json().encode())
    except Exception:
        # The parent exposes fixed reason codes, never third-party diagnostics.
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
