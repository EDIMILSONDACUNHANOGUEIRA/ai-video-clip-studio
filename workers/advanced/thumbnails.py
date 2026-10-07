"""Bounded JPEG candidates taken from the authorized rendered video itself."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from backend.schemas.advanced_quality import ThumbnailCandidate, ThumbnailReport
from workers.advanced.quality import frame_metrics, gray_frame, media_sha256, sample_times
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaProbe, _source


@dataclass(frozen=True)
class ThumbnailArtifact:
    candidate_index: int
    path: Path  # Private; the caller registers this in authorized project storage.
    sha256: str


@dataclass(frozen=True)
class ThumbnailBatch:
    report: ThumbnailReport
    artifacts: tuple[ThumbnailArtifact, ...]

    def public_report(self):
        return self.report.model_dump(mode="json")


def ranking_score(metrics):
    exposure = max(0.0, 1 - abs(metrics["mean_luma"] - 0.5) * 2)
    contrast = min(1.0, metrics["contrast"] / 0.25)
    edges = min(1.0, metrics["edge_difference"] / 0.18)
    return (0.3 * exposure + 0.35 * contrast + 0.35 * edges) * (
        1 - metrics["near_black_pixel_fraction"]
    )


PRESET_FORMATS = {
    # One vertical cover serves Shorts, Reels and TikTok; YouTube needs 16:9.
    "cover": {"size": (1080, 1920), "platforms": ["youtube_shorts", "instagram_reels", "tiktok"],
              "text_y": 0.30, "font": 92},
    "youtube": {"size": (1280, 720), "platforms": ["youtube"], "text_y": 0.20, "font": 72},
}


def overlay_ass(width, height, title, cta, *, text_y, font):
    """Escaped title/CTA card; the vertical cover keeps text inside Reels' 3:4 grid."""
    from workers.captions.renderer import ass_text

    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Title,DejaVu Sans,{font},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,6,2,5,40,40,40,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    text = ass_text(title) + (
        "\\N{\\fs" + str(round(font * 0.55)) + "\\c&H003BD4FF&}" + ass_text(cta) if cta else ""
    )
    lines.append(
        "Dialogue: 0,0:00:00.00,0:00:10.00,Title,,0,0,0,,"
        + "{\\an5\\pos(" + f"{width // 2},{round(height * text_y)}" + ")}" + text
    )
    return "\n".join(lines) + "\n"


class ThumbnailAgent:
    def __init__(self, runner: FFmpegRunner):
        self.runner = runner

    def presets(self, path, directory, *, expected_sha256, time_us, title=None, cta=None,
                check=lambda: None) -> dict:
        """Platform-sized JPEGs from the best measured frame, with optional plain text."""
        from workers.captions.renderer import FONT_DIRECTORY
        from workers.rendering.clips import filter_path

        destination = Path(directory).resolve(strict=True)
        files = []
        with self.runner.total_budget():
            path = _source(path)
            if media_sha256(path, check=check) != expected_sha256:
                raise MediaError("THUMBNAIL_SOURCE_MISMATCH", "O vídeo não corresponde ao export.")
            metadata = MediaProbe(self.runner).inspect(path, max_duration_seconds=14400)
            if type(time_us) is not int or not 0 <= time_us < metadata["duration_us"]:
                raise ValueError("Thumbnail time outside export")
            seek = max(0, time_us + metadata["canonical_origin_us"] - (metadata["format_start_us"] or 0))
            for name, spec in PRESET_FORMATS.items():
                check()
                width, height = spec["size"]
                if name == "youtube":
                    # Upper-centered 16:9 band of the vertical frame (faces usually sit there).
                    video = ("crop=w=iw:h=trunc(iw*9/16/2)*2:x=0:y='min(max(ih*0.38-oh/2,0),ih-oh)',"
                             f"scale={width}:{height},setsar=1")
                else:
                    video = f"scale={width}:{height},setsar=1"
                if title:
                    ass = destination / f"overlay-{name}-{expected_sha256[:12]}.ass"
                    with ass.open("x", encoding="utf-8") as stream:
                        stream.write(overlay_ass(width, height, title, cta, text_y=spec["text_y"],
                                                 font=spec["font"]))
                    video += (",ass=filename=" + filter_path(ass) + ":fontsdir="
                              + filter_path(FONT_DIRECTORY))
                content = self.runner._run(
                    [
                        self.runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin",
                        "-protocol_whitelist", "file,pipe", "-ss", f"{seek / 1e6:.6f}",
                        "-i", str(path), "-map", f"0:{metadata['video_stream_index']}", "-an",
                        "-vf", video, "-frames:v", "1", "-q:v", "2", "-map_metadata", "-1",
                        "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
                    ],
                    code="THUMBNAIL_PRESET_FAILED", phase="thumbnail",
                )
                if not content.startswith(b"\xff\xd8") or not content.endswith(b"\xff\xd9"):
                    raise MediaError("THUMBNAIL_FRAME_INVALID", "Uma miniatura não pôde ser validada.")
                target = destination / f"preset-{name}-{expected_sha256[:16]}-{time_us}.jpg"
                with target.open("xb") as stream:
                    stream.write(content)
                files.append({
                    "format": name, "path": str(target), "width": width, "height": height,
                    "platforms": spec["platforms"], "sha256": hashlib.sha256(content).hexdigest(),
                    "text_overlay": bool(title),
                })
        return {
            "version": "thumbnail-presets-v1",
            "output_time_us": time_us,
            "files": files,
            "notes": ["REELS_GRID_SHOWS_CENTER_3_4", "TEXT_IS_USER_OR_GROUNDED_SUGGESTION"],
        }

    def generate(
        self,
        path,
        destination_directory,
        *,
        expected_sha256,
        context_times_us=(),
        limit=4,
        check=lambda: None,
    ) -> ThumbnailBatch:
        if type(limit) is not int or not 1 <= limit <= 4:
            raise ValueError("Invalid thumbnail limit")
        if (
            not isinstance(expected_sha256, str)
            or len(expected_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_sha256)
        ):
            raise ValueError("Expected an authorized SHA256")
        destination = Path(destination_directory).resolve(strict=True)
        if not destination.is_dir():
            raise MediaError(
                "THUMBNAIL_DIRECTORY_INVALID", "A pasta privada das miniaturas não está disponível."
            )
        candidates, artifacts, warnings = [], [], []

        def remaining():
            check()
            self.runner._remaining_timeout()

        with self.runner.total_budget():
            path = _source(path)
            digest = media_sha256(path, check=remaining)
            if digest != expected_sha256:
                raise MediaError(
                    "THUMBNAIL_SOURCE_MISMATCH", "O vídeo não corresponde ao export autorizado."
                )
            metadata = MediaProbe(self.runner).inspect(path, max_duration_seconds=14400)
            times = sample_times(metadata["duration_us"], context_times_us=context_times_us)
            targets = [
                destination / f"frame-{digest[:16]}-{i}-{t}.jpg" for i, t in enumerate(times)
            ]
            # Preflight prevents a retry from silently replacing any previous file.
            if any(target.exists() or target == path for target in targets):
                raise MediaError(
                    "THUMBNAIL_OUTPUT_EXISTS",
                    "Uma miniatura já existe; nenhum arquivo foi substituído.",
                )
            for index, (time_us, target) in enumerate(zip(times, targets, strict=True)):
                remaining()
                try:
                    metrics = frame_metrics(gray_frame(self.runner, path, metadata, time_us))
                    seek_us = max(
                        0,
                        time_us
                        + metadata["canonical_origin_us"]
                        - (metadata["format_start_us"] or 0),
                    )
                    args = [
                        self.runner.ffmpeg_path,
                        "-hide_banner",
                        "-v",
                        "error",
                        "-nostdin",
                        "-protocol_whitelist",
                        "file,pipe",
                        "-ss",
                        f"{seek_us / 1e6:.6f}",
                        "-i",
                        str(path),
                        "-map",
                        f"0:{metadata['video_stream_index']}",
                        "-an",
                        "-vf",
                        "scale=w='min(640,iw)':h=-2,setsar=1",
                        "-frames:v",
                        "1",
                        "-q:v",
                        "3",
                        "-map_metadata",
                        "-1",
                        "-f",
                        "image2pipe",
                        "-c:v",
                        "mjpeg",
                        "pipe:1",
                    ]
                    content = self.runner._run(
                        args, code="THUMBNAIL_FRAME_FAILED", phase="thumbnail"
                    )
                    if (
                        not 4 <= len(content) <= 1_000_000
                        or not content.startswith(b"\xff\xd8")
                        or not content.endswith(b"\xff\xd9")
                    ):
                        raise MediaError(
                            "THUMBNAIL_FRAME_INVALID", "Uma miniatura não pôde ser validada."
                        )
                    remaining()
                    with target.open("xb") as stream:
                        stream.write(content)
                    checksum = hashlib.sha256(content).hexdigest()
                    artifacts.append(ThumbnailArtifact(index, target, checksum))
                    candidates.append(
                        ThumbnailCandidate(
                            candidate_index=index,
                            output_time_us=time_us,
                            sha256=checksum,
                            score=ranking_score(metrics),
                            selected=False,
                            **metrics,
                        )
                    )
                except MediaAbort:
                    raise
                except MediaError as exc:
                    if exc.code == "media_timeout":
                        raise
                    warnings.append("THUMBNAIL_SAMPLE_UNAVAILABLE")
            if media_sha256(path, check=remaining) != digest:
                raise MediaError(
                    "THUMBNAIL_SOURCE_CHANGED", "O export mudou durante a geração das miniaturas."
                )
            selected = [
                candidate.candidate_index
                for candidate in sorted(candidates, key=lambda c: (-c.score, c.output_time_us))[
                    :limit
                ]
            ]
            candidates = [
                ThumbnailCandidate.model_validate(
                    {**c.model_dump(), "selected": c.candidate_index in selected}
                )
                for c in candidates
            ]
            if any(c.near_black_pixel_fraction >= 0.98 for c in candidates):
                warnings.append("NEAR_BLACK_THUMBNAIL_CANDIDATE")
            if not candidates:
                warnings.append("NO_THUMBNAIL_CANDIDATES")
            return ThumbnailBatch(
                ThumbnailReport(
                    source_sha256=digest,
                    candidates=candidates,
                    selected_candidate_indices=selected,
                    warnings=sorted(set(warnings)),
                ),
                tuple(artifacts),
            )
