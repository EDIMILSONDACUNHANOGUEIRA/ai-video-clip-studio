"""Opt-in professional tools attached to the existing immutable render pipeline.

Audio is prepared on the exact EDL before music/SFX, and captions are inspected
from the exported SRT on the output timeline. Returned file paths are private
artifact transaction inputs; public metadata contains only IDs, hashes and URLs.
"""

from __future__ import annotations

import hashlib
import json
import re
import wave
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from backend.schemas.advanced_editing import AdvancedEditingOptions
from backend.schemas.color import ColorProfile
from backend.schemas.output import validate_canvas
from workers.advanced.audio.diarization import SpeakerAnalysisService, map_speakers_to_words
from workers.advanced.audio.enhancement import VoiceEnhancementAgent, read_pcm
from workers.advanced.color import ColorUnavailable, bake_color_cube
from workers.advanced.quality import QualityAgent, media_sha256
from workers.advanced.thumbnails import ThumbnailAgent
from workers.rendering.audio_processing import canonical_edl, edl_digest, processing_filter
from workers.rendering.graph import bounded_graph_command
from workers.rendering.media import (
    FFmpegRunner,
    MediaAbort,
    MediaError,
    _destination,
    _source,
    _stream_index,
)

MAX_SRT_BYTES = 2_000_000
_SRT_TIME = re.compile(r"^(\d{2,4}):(\d{2}):(\d{2}),(\d{3})$")


def exported_srt_cues(path: Path | None) -> list[dict]:
    """Read only the renderer's own bounded SRT, preserving its output times."""
    if path is None:
        return []
    path = _source(path)
    if path.stat().st_size > MAX_SRT_BYTES:
        raise ValueError("SRT export exceeds review budget")
    try:
        content = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except UnicodeError:
        raise ValueError("Invalid SRT export encoding") from None
    if not content:
        return []

    def time_us(value):
        match = _SRT_TIME.fullmatch(value)
        if not match:
            raise ValueError("Invalid exported SRT timestamp")
        hours, minutes, seconds, milliseconds = map(int, match.groups())
        if minutes >= 60 or seconds >= 60 or hours > 9999:
            raise ValueError("Invalid exported SRT timestamp")
        return ((hours * 60 + minutes) * 60 + seconds) * 1_000_000 + milliseconds * 1000

    cues = []
    for block in re.split(r"\n[ \t]*\n", content):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].isdigit() or len(lines[1].split(" --> ")) != 2:
            raise ValueError("Invalid exported SRT cue")
        start, end = lines[1].split(" --> ")
        text = " ".join(lines[2:]).strip()
        if len(text) > 2000 or len(cues) >= 5000:
            raise ValueError("Exported SRT exceeds caption review budget")
        cues.append({"start_us": time_us(start), "end_us": time_us(end), "text": text})
    return cues


def prepare_voice_pcm(
    source, destination, metadata, edl, *, runner, voice_filter="", check=lambda: None
):
    """PCM16 stereo 48 kHz on exact output EDL; no manual gain/music/SFX."""
    edl = canonical_edl(edl)
    if metadata.get("has_audio") is not True:
        raise ValueError("Voice preparation requires an actual source audio stream")
    source = _source(source)
    destination = _destination(Path(destination), source)
    start = (metadata["canonical_origin_us"] + edl["source_start_us"]) / 1e6
    source_duration = (edl["source_end_us"] - edl["source_start_us"]) / 1e6
    seek = max(0, start - (metadata.get("format_start_us") or 0) / 1e6 - 2)
    count = len(edl["intervals"])
    filters = [
        f"[0:{_stream_index(metadata['audio_stream_index'])}]asetpts=PTS-{start:.6f}/TB,"
        "aresample=async=1:first_pts=0,aformat=sample_rates=48000:channel_layouts=stereo,"
        f"apad,atrim=duration={source_duration:.6f},asplit={count}"
        + "".join(f"[s{i}]" for i in range(count))
    ]
    for index, span in enumerate(edl["intervals"]):
        a = (span["source_start_us"] - edl["source_start_us"]) / 1e6
        b = (span["source_end_us"] - edl["source_start_us"]) / 1e6
        filters.append(
            f"[s{index}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-{a:.6f}/TB[a{index}]"
        )
    filters.append(
        "".join(f"[a{i}]" for i in range(count))
        + f"concat=n={count}:v=0:a=1"
        + ("[raw]" if voice_filter else "[out]")
    )
    if voice_filter:
        filters.append(f"[raw]{voice_filter}[out]")
    arguments = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-copyts",
        "-progress",
        "pipe:1",
        "-nostats",
        "-threads",
        "2",
        "-filter_complex_threads",
        "2",
        "-protocol_whitelist",
        "file,pipe",
        "-seek_timestamp",
        "0",
        "-ss",
        f"{seek:.6f}",
        "-i",
        str(source),
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[out]",
        "-vn",
        "-t",
        f"{edl['output_duration_us'] / 1e6:.6f}",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        "-f",
        "wav",
        str(destination),
    ]
    arguments = bounded_graph_command(runner, arguments, destination.parent)
    check()
    with runner.total_budget():
        runner._run(
            arguments,
            code="VOICE_PREPARATION_FAILED",
            phase="advanced_audio",
            progress=lambda _: check(),
        )
        check()
        # Enforce the same exact shape accepted by the enhancement and renderer.
        samples = read_pcm(destination)
        expected_frames = round(edl["output_duration_us"] * 48000 / 1_000_000)
        if len(samples) != expected_frames or samples.shape[1] != 2:
            raise MediaError(
                "VOICE_PREPARATION_TIMING", "O áudio preparado não preservou a timeline solicitada."
            )
    return destination


@dataclass(frozen=True)
class PreparedProfessional:
    edl_sha256: str
    render_kwargs: dict = field(default_factory=dict)
    public_metadata: dict = field(default_factory=dict)
    voice_artifact: Path | None = None


class ProfessionalPipeline:
    def __init__(self, options, settings, workspace, *, check=lambda: None):
        self.options = AdvancedEditingOptions.model_validate(options)
        self.settings, self.workspace, self.check = settings, Path(workspace).resolve(), check
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise ValueError("Expected an existing private job workspace")
        self._prepared_cache = {}

    def runner(self, seconds=30):
        self.check()
        return FFmpegRunner(
            self.settings.ffmpeg_path, self.settings.ffprobe_path, seconds, cpu_threads=2
        )

    def prepare(self, source, metadata, edl, segments, *, manual_volume=1, audio_processing=None):
        self.check()
        edl = canonical_edl(edl)
        digest = edl_digest(edl)
        voice_filter = processing_filter(audio_processing, edl, volume=manual_volume)
        key = (digest, manual_volume, voice_filter, str(Path(source).resolve()))
        if key in self._prepared_cache:
            return self._prepared_cache[key]
        render_kwargs, public = {}, {}
        voice_artifact = None
        if self.options.color is not None:
            profile = ColorProfile.model_validate(self.options.color)
            try:
                self.check()
                content = bake_color_cube(profile)
                self.check()
                lut = self.workspace / f"color-{uuid4().hex}.cube"
                with lut.open("xb") as stream:
                    stream.write(content)
                render_kwargs["color_lut"] = lut
                public["color"] = {
                    "provider": "opencolorio",
                    "applied": True,
                    "profile": profile.model_dump(mode="json"),
                    "lut_sha256": hashlib.sha256(content).hexdigest(),
                    "warnings": [
                        "SDR_REC709_DISPLAY_GAMMA_2_4_DECLARED",
                        "UNKNOWN_LOG_HDR_INPUT_REQUIRES_CONVERSION",
                    ],
                }
            except ColorUnavailable:
                public["color"] = {
                    "provider": "opencolorio",
                    "applied": False,
                    "profile": profile.model_dump(mode="json"),
                    "warnings": ["OCIO_UNAVAILABLE"],
                }
        needs_audio = self.options.voice_enhancement or self.options.speaker_analysis
        if needs_audio and metadata.get("has_audio") is not True:
            if self.options.voice_enhancement:
                public["voice_enhancement"] = {
                    "applied": False,
                    "provider": "unavailable",
                    "reason": "no_audio_stream",
                    "warnings": [],
                }
            if self.options.speaker_analysis:
                public["speaker_analysis"] = {
                    "available": False,
                    "provider": "unavailable",
                    "warnings": ["PYANNOTE_NO_AUDIO_STREAM"],
                    "identity_available": False,
                    "face_voice_association_available": False,
                }
        elif needs_audio:
            self._prepare_audio(
                source,
                metadata,
                edl,
                segments,
                manual_volume,
                audio_processing,
                voice_filter,
                render_kwargs,
                public,
            )
            voice_artifact = render_kwargs.get("voice_override")
        requested_video = [
            key
            for key in ("object_tracking", "segment_subject", "upscale", "interpolate")
            if getattr(self.options, key)
        ]
        if requested_video:
            public["advanced_video"] = {
                "version": "advanced-video-v1",
                "requested": requested_video,
                "status": "unavailable",
                "warnings": ["ADVANCED_VIDEO_PROVIDER_UNAVAILABLE"],
                "artifacts": [],
            }
        prepared = PreparedProfessional(digest, render_kwargs, public, voice_artifact)
        self._prepared_cache[key] = prepared
        return prepared

    def _prepare_audio(
        self,
        source,
        metadata,
        edl,
        segments,
        manual_volume,
        audio_processing,
        voice_filter,
        render_kwargs,
        public,
    ):
        source = _source(source)
        before = media_sha256(source, check=self.check)
        pcm, pcm_raw = None, None
        if self.options.voice_enhancement:
            if manual_volume != 1:
                public["voice_enhancement"] = {
                    "applied": False,
                    "provider": "unavailable",
                    "reason": "manual_audio_preserved",
                    "warnings": [],
                }
            else:
                try:
                    pcm = prepare_voice_pcm(
                        source,
                        self.workspace / f"voice-input-{uuid4().hex}.wav",
                        metadata,
                        edl,
                        runner=self.runner(
                            min(30, getattr(self.settings, "audio_analysis_timeout_seconds", 60))
                        ),
                        voice_filter=voice_filter,
                        check=self.check,
                    )
                    destination = self.workspace / f"voice-enhanced-{uuid4().hex}.wav"
                    enhanced, report = VoiceEnhancementAgent.from_settings(self.settings).enhance(
                        pcm,
                        destination,
                        work_directory=self.workspace,
                        speech_present=self._speech_present(segments, edl),
                        manual_audio=False,
                        check=self.check,
                    )
                    public["voice_enhancement"] = report.model_dump(mode="json")
                    if enhanced is not None and report.applied:
                        render_kwargs["voice_override"] = Path(enhanced)
                        # Already applied to the PCM before enhancement. Do not
                        # normalize/denoise again during the music/SFX render.
                        render_kwargs["audio_processing"] = None
                        if audio_processing is not None:
                            public["voice_enhancement"]["pre_enhancement_measurement"] = (
                                audio_processing.model_dump(mode="json")
                                if hasattr(audio_processing, "model_dump")
                                else audio_processing
                            )
                except MediaAbort:
                    raise
                except (OSError, ValueError, MediaError, wave.Error):
                    self.check()
                    public["voice_enhancement"] = {
                        "applied": False,
                        "provider": "unavailable",
                        "reason": "voice_preparation_unavailable",
                        "warnings": [],
                    }
        if self.options.speaker_analysis:
            service = SpeakerAnalysisService.from_settings(self.settings)
            if getattr(self.settings, "pyannote_model_directory", None) is None:
                public["speaker_analysis"] = {
                    "available": False,
                    "provider": "unavailable",
                    "warnings": ["PYANNOTE_LOCAL_WEIGHTS_REQUIRED"],
                    "identity_available": False,
                    "face_voice_association_available": False,
                }
            else:
                try:
                    # Diarization uses a contiguous source window, not the
                    # compressed output EDL; word indices remain canonical.
                    from workers.rendering.edl import edit_decision_list

                    canonical = edit_decision_list(
                        edl["source_start_us"], edl["source_end_us"], None
                    )
                    pcm_raw = prepare_voice_pcm(
                        source,
                        self.workspace / f"speaker-input-{uuid4().hex}.wav",
                        metadata,
                        canonical,
                        runner=self.runner(
                            min(30, getattr(self.settings, "audio_analysis_timeout_seconds", 60))
                        ),
                        check=self.check,
                    )
                    report = service.analyze(
                        pcm_raw,
                        source_start_us=edl["source_start_us"],
                        work_directory=self.workspace,
                        check=self.check,
                    )
                    public["speaker_analysis"] = report.model_dump(mode="json")
                    public["speaker_analysis"]["word_overlay"] = map_speakers_to_words(
                        report, segments
                    )
                except MediaAbort:
                    raise
                except (OSError, ValueError, MediaError, wave.Error):
                    self.check()
                    public["speaker_analysis"] = {
                        "available": False,
                        "provider": "unavailable",
                        "warnings": ["PYANNOTE_INPUT_UNAVAILABLE"],
                        "identity_available": False,
                        "face_voice_association_available": False,
                    }
        self.check()
        if media_sha256(source, check=self.check) != before:
            raise MediaError(
                "ADVANCED_SOURCE_CHANGED", "A fonte mudou durante a preparação profissional."
            )

    @staticmethod
    def _speech_present(segments, edl):
        return bool(
            any(
                isinstance(s, dict)
                and type(s.get("start_us")) is int
                and type(s.get("end_us")) is int
                and isinstance(s.get("text"), str)
                and s["text"].strip()
                and any(
                    s["start_us"] < span["source_end_us"] and s["end_us"] > span["source_start_us"]
                    for span in edl["intervals"]
                )
                for s in segments[:5000]
            )
        )

    def finish(
        self, result, prepared, *, clip_id, revision_id, clip_index=1,
        expected_audio=None, expected_size=(1080, 1920),
    ):
        self.check()
        expected_size = validate_canvas(expected_size)
        if type(clip_index) is not int or not 1 <= clip_index <= 100:
            raise ValueError("Invalid clip artifact index")
        if edl_digest(result["edit_decision_list"]) != prepared.edl_sha256:
            raise MediaError(
                "ADVANCED_EDL_CHANGED",
                "A preparação profissional não corresponde à timeline renderizada.",
            )
        items, metadata = [], dict(prepared.public_metadata)
        scope = {"clip_id": str(clip_id), "revision_id": str(revision_id)}

        def json_artifact(kind, content):
            path = self.workspace / f"{kind}-{uuid4().hex}.json"
            with path.open("x", encoding="utf-8") as stream:
                json.dump(content, stream, ensure_ascii=False, allow_nan=False)
            items.append(
                {
                    "kind": f"{kind}_{clip_index}",
                    "id": str(uuid4()),
                    "path": str(path),
                    "mime_type": "application/json",
                    "metadata": scope,
                }
            )

        if prepared.voice_artifact is not None:
            identifier = str(uuid4())
            items.append(
                {
                    "kind": f"enhanced_voice_{clip_index}",
                    "id": identifier,
                    "path": str(prepared.voice_artifact),
                    "mime_type": "audio/wav",
                    "metadata": {**scope, "voice_enhancement": metadata["voice_enhancement"]},
                }
            )
            metadata["voice_enhancement"] = {
                **metadata["voice_enhancement"],
                "id": identifier,
                "content_url": f"/v1/artifacts/{identifier}/content",
            }
        digest = None
        if self.options.quality_review:
            if getattr(self.settings, "professional_quality_enabled", True):
                try:
                    captions = exported_srt_cues(
                        Path(result["caption_paths"]["srt"])
                        if result.get("caption_paths", {}).get("srt")
                        else None
                    )
                except (OSError, ValueError, MediaError):
                    self.check()
                    captions = None
                digest = media_sha256(Path(result["path"]), check=self.check)
                report = QualityAgent(
                    self.runner(min(40, getattr(self.settings, "analysis_timeout_seconds", 30)))
                ).run(
                    result["path"],
                    expected_duration_us=result["output_duration_us"],
                    expected_size=expected_size,
                    expected_audio=expected_audio,
                    captions=captions if captions is not None else [None],
                    caption_style=result.get("captions", {}).get("style"),
                    expected_sha256=digest,
                    check=self.check,
                )
                if report.status == "FAIL":
                    raise MediaError(
                        "PROFESSIONAL_QUALITY_REJECTED",
                        "A revisão técnica do export encontrou uma falha; a versão anterior foi preservada.",
                    )
                metadata["professional_quality"] = report.model_dump(mode="json")
                json_artifact("quality_report", metadata["professional_quality"])
            else:
                metadata["professional_quality_unavailable"] = {
                    "reason": "disabled",
                    "automatic_changes": False,
                }
        if self.options.thumbnails:
            if getattr(self.settings, "professional_thumbnails_enabled", True):
                digest = digest or media_sha256(Path(result["path"]), check=self.check)
                directory = self.workspace / f"thumbs-{uuid4().hex}"
                directory.mkdir(mode=0o700)
                batch = ThumbnailAgent(
                    self.runner(min(30, getattr(self.settings, "analysis_timeout_seconds", 30)))
                ).generate(
                    result["path"], directory, expected_sha256=digest, limit=4, check=self.check
                )
                descriptors = {}
                for artifact in batch.artifacts:
                    identifier = str(uuid4())
                    descriptors[artifact.candidate_index] = {
                        "id": identifier,
                        "content_url": f"/v1/artifacts/{identifier}/content",
                    }
                    items.append(
                        {
                            "kind": f"thumbnail_{clip_index}_{artifact.candidate_index}",
                            "id": identifier,
                            "path": str(artifact.path),
                            "mime_type": "image/jpeg",
                            "metadata": {
                                **scope,
                                "candidate_index": artifact.candidate_index,
                                "sha256": artifact.sha256,
                            },
                        }
                    )
                report = batch.public_report()
                report["candidates"] = [
                    {**candidate, **descriptors[candidate["candidate_index"]]}
                    for candidate in report["candidates"]
                ]
                if self.options.thumbnail_presets and batch.report.selected_candidate_indices:
                    best = next(
                        c for c in batch.report.candidates
                        if c.candidate_index == batch.report.selected_candidate_indices[0]
                    )
                    text = self.options.thumbnail_text
                    presets = ThumbnailAgent(
                        self.runner(min(30, getattr(self.settings, "analysis_timeout_seconds", 30)))
                    ).presets(
                        result["path"], directory, expected_sha256=digest,
                        time_us=best.output_time_us,
                        title=text.title if text else None, cta=text.cta if text else None,
                        check=self.check,
                    )
                    for preset in presets["files"]:
                        identifier = str(uuid4())
                        items.append({
                            "kind": f"thumbnail_preset_{clip_index}_{preset['format']}",
                            "id": identifier,
                            "path": preset.pop("path"),
                            "mime_type": "image/jpeg",
                            "metadata": {**scope, **preset},
                        })
                        preset.update(id=identifier, content_url=f"/v1/artifacts/{identifier}/content")
                    report["presets"] = presets
                metadata["thumbnails"] = report
                json_artifact("thumbnail_report", report)
            else:
                metadata["thumbnails"] = {
                    "candidates": [],
                    "warnings": ["THUMBNAILS_DISABLED"],
                    "generated_content": False,
                    "aesthetic_quality_assessed": False,
                }
        if any(getattr(self.options, name) for name in ("object_tracking", "segment_subject", "upscale", "interpolate")):
            from workers.advanced.video_tools import ProfessionalVideoTools

            extra, visual_metadata = ProfessionalVideoTools(
                self.settings, self.workspace, check=self.check
            ).run(result["path"], self.options, clip_id=clip_id,
                  revision_id=revision_id, clip_index=clip_index)
            items.extend(extra)
            metadata.update(visual_metadata)
        return items, metadata
