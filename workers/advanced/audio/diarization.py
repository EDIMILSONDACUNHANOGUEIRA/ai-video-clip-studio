"""Anonymous pyannote speaker analysis from an explicitly prepared local pack."""

import json
import sys
from pathlib import Path
from uuid import uuid4

from backend.schemas.advanced_audio import SpeakerAnalysis
from workers.advanced.audio.enhancement import read_pcm
from workers.advanced.audio.runtime import file_digest, run_bounded, verified

MAX_MODEL_PACK = 1536 * 1024**2
MAX_OUTPUT = 128 * 1024


def verify_model_pack(directory, manifest_sha256):
    """Trusted manifest records every file, including configs, not just weights.

    Preparation/term acceptance is intentionally external. This function cannot
    download, authenticate, accept licenses or load a model from a Hub ID.
    """
    directory = Path(directory)
    if not directory.is_absolute() or not directory.is_dir() or directory.is_symlink():
        raise ValueError("Expected local pyannote directory")
    manifest_path = directory / "studio-audio-manifest.json"
    verified(manifest_path, manifest_sha256, 64 * 1024)
    manifest = json.loads(manifest_path.read_bytes())
    if set(manifest) != {"version", "provider", "files", "license"} or manifest["version"] != 1 or manifest["provider"] != "pyannote-community-1" or manifest["license"] != "CC-BY-4.0":
        raise ValueError("Invalid local speaker manifest")
    files = manifest["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 128:
        raise ValueError("Invalid local speaker model pack")
    names, total = set(), 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "bytes"}:
            raise ValueError("Invalid speaker manifest entry")
        name = item["path"]
        relative = Path(name)
        if not isinstance(name, str) or relative.is_absolute() or ".." in relative.parts or ":" in name or "\\" in name or name in names:
            raise ValueError("Invalid speaker manifest path")
        path = directory / relative
        if not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError("Speaker file outside pack")
        verified(path, item["sha256"], MAX_MODEL_PACK)
        if type(item["bytes"]) is not int or path.stat().st_size != item["bytes"]:
            raise ValueError("Speaker model size mismatch")
        total += item["bytes"]
        if total > MAX_MODEL_PACK:
            raise ValueError("Speaker pack exceeds memory budget")
        names.add(name)
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file() and p != manifest_path}
    if names != actual or "config.yaml" not in names:
        raise ValueError("Unlisted or missing speaker pack files")
    return directory


class SpeakerAnalysisService:
    def __init__(self, *, enabled=False, offline_verified=False, model_directory=None,
                 model_manifest_sha256=None, timeout_seconds=60):
        if type(enabled) is not bool or type(offline_verified) is not bool:
            raise ValueError("Invalid diarization flags")
        self.enabled, self.offline_verified = enabled, offline_verified
        self.model_directory, self.model_manifest_sha256 = model_directory, model_manifest_sha256
        self.timeout_seconds, self.last_process_metrics = timeout_seconds, None

    @classmethod
    def from_settings(cls, settings):
        return cls(enabled=getattr(settings, "diarization_enabled", False),
                   offline_verified=getattr(settings, "audio_offline_verified", False),
                   model_directory=getattr(settings, "pyannote_model_directory", None),
                   model_manifest_sha256=getattr(settings, "pyannote_model_manifest_sha256", None),
                   timeout_seconds=getattr(settings, "audio_analysis_timeout_seconds", 60))

    def readiness(self):
        if not self.enabled:
            return "disabled"
        if not self.offline_verified:
            return "offline_guard_required"
        if self.model_directory is None:
            return "local_weights_required"
        try:
            verify_model_pack(self.model_directory, self.model_manifest_sha256)
        except (OSError, TypeError, ValueError):
            return "model_pack_unverified"
        return "ready"

    def analyze(self, source, *, source_start_us=0, work_directory, check=lambda: None):
        check()
        source = Path(source).resolve()
        samples = read_pcm(source)
        if type(source_start_us) is not int or not 0 <= source_start_us <= 14_400_000_000:
            raise ValueError("Invalid canonical source offset")
        end_us = source_start_us + round(len(samples) * 1_000_000 / 48000)
        base = dict(source_start_us=source_start_us, source_end_us=end_us)

        def fallback(reason):
            return SpeakerAnalysis(provider="disabled" if reason == "disabled" else "unavailable",
                                   warnings=["PYANNOTE_" + reason.upper()], **base)

        reason = self.readiness()
        if reason != "ready":
            return fallback(reason)
        before = file_digest(source, maximum=48_000 * 120 * 4 + 4096)
        directory = Path(work_directory).resolve()
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError("Expected existing private temporary directory")
        attempt = directory / ("speakers-" + uuid4().hex)
        attempt.mkdir(mode=0o700)
        request_path, result_path = attempt / "request.json", attempt / "result.json"
        payload = dict(source=str(source), source_sha256=before,
                       model_directory=str(self.model_directory), model_manifest_sha256=self.model_manifest_sha256,
                       result=str(result_path), **base)
        with request_path.open("xb") as stream:
            stream.write(json.dumps(payload, separators=(",", ":")).encode())
        reason, self.last_process_metrics = run_bounded(
            [sys.executable, "-m", "workers.advanced.audio.pyannote_worker", str(request_path)],
            directory=Path(__file__).resolve().parents[3], timeout_seconds=self.timeout_seconds,
            check=check, output_path=result_path, output_limit=MAX_OUTPUT, rss_limit=2 * 1024**3)
        if reason != "completed":
            return fallback(reason)
        try:
            if result_path.stat().st_size > MAX_OUTPUT:
                return fallback("output_limit")
            result = SpeakerAnalysis.model_validate_json(result_path.read_bytes())
            if not result.available or result.model_sha256 != self.model_manifest_sha256 or result.source_start_us != source_start_us or result.source_end_us != end_us:
                return fallback("response_invalid")
        except (OSError, ValueError):
            return fallback("response_invalid")
        check()
        if file_digest(source, maximum=48_000 * 120 * 4 + 4096) != before:
            raise ValueError("Canonical voice changed during diarization")
        return result


def map_speakers_to_words(analysis, segments):
    """Return a separate index overlay; never rewrite canonical transcript words.

    Only one turn covering at least 80% of a word is accepted. Boundaries,
    overlap, and unknown turns remain unassigned. No face/voice association.
    """
    analysis = SpeakerAnalysis.model_validate(analysis)
    overlay = []
    if not analysis.available:
        return overlay
    if len(segments) > 5000:
        raise ValueError("Transcript exceeds bounds")
    for si, segment in enumerate(segments):
        words = segment.get("words") or []
        if len(words) > 5000:
            raise ValueError("Transcript words exceed bounds")
        for wi, word in enumerate(words):
            a, b = word.get("start_us"), word.get("end_us")
            if type(a) is not int or type(b) is not int or not 0 <= a < b:
                continue
            overlaps = [t for t in analysis.turns if min(b, t.end_us) > max(a, t.start_us)]
            if len(overlaps) == 1 and (min(b, overlaps[0].end_us) - max(a, overlaps[0].start_us)) / (b - a) >= 0.8:
                overlay.append({"segment_index": si, "word_index": wi, "speaker": overlaps[0].speaker})
            if len(overlay) > 10000:
                raise ValueError("Speaker overlay exceeds bounds")
    return overlay
