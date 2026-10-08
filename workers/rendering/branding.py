"""Optional branded export: intro + verified clip + outro as one extra MP4.

The main clip, its captions and sidecars are never modified; this produces an
additional artifact whose timeline offset is reported explicitly.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from workers.rendering.media import FFmpegRunner, MediaError, MediaProbe, _destination, _source

MAX_BRAND_CLIP_US = 10_000_000


def branded_export(runner: FFmpegRunner, main: Path, destination: Path, *, intro=None, outro=None, output_format=None):
    if intro is None and outro is None:
        raise MediaError("BRANDED_EXPORT_EMPTY", "Defina uma intro ou um outro no kit da marca.")
    probe = MediaProbe(runner)
    from backend.schemas.output import output_size

    width, height = output_size(output_format)
    main = _source(main)
    destination = _destination(destination, main)
    parts = [p for p in (intro, main, outro) if p is not None]
    metadata = [probe.inspect(_source(p), max_duration_seconds=301) for p in parts]
    main_index = parts.index(main)
    for index, item in enumerate(metadata):
        if index != main_index and not 500_000 <= item["duration_us"] <= MAX_BRAND_CLIP_US:
            raise MediaError("BRAND_CLIP_INVALID", "Intro e outro precisam ter até 10 segundos.")
    arguments = [runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n"]
    for path in parts:
        arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(path)])
    filters, labels = [], []
    for index, item in enumerate(metadata):
        seconds = item["duration_us"] / 1e6
        filters.append(
            f"[{index}:{item['video_stream_index']}]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,"
            f"trim=duration={seconds:.6f},setpts=PTS-STARTPTS[v{index}]"
        )
        if index == main_index and item["has_audio"]:
            filters.append(
                f"[{index}:{item['audio_stream_index']}]aresample=48000,"
                f"aformat=channel_layouts=stereo,atrim=duration={seconds:.6f},asetpts=PTS-STARTPTS[a{index}]"
            )
        else:
            # Brand clips are silent normalized visuals; keep A/V spans aligned.
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={seconds:.6f}[a{index}]")
        labels.append(f"[v{index}][a{index}]")
    filters.append("".join(labels) + f"concat=n={len(parts)}:v=1:a=1[v][a]")
    arguments.extend([
        "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
        "-map_metadata", "-1", "-f", "mp4", str(destination),
    ])
    runner._run(arguments, code="BRANDED_EXPORT_FAILED", phase="render")
    output = probe.inspect(destination, max_duration_seconds=330)
    expected = sum(item["duration_us"] for item in metadata)
    if (
        (output["width"], output["height"]) != (width, height)
        or Fraction(output["avg_frame_rate"]) != 30
        or not output["has_audio"]
        or abs(output["duration_us"] - expected) > 150_000
    ):
        raise MediaError("BRANDED_EXPORT_INVALID", "O export com intro/outro não foi validado.")
    runner.decode(destination, video_stream_index=output["video_stream_index"],
                  audio_stream_index=output["audio_stream_index"])
    return {
        "path": str(destination),
        "duration_us": output["duration_us"],
        "main_offset_us": metadata[0]["duration_us"] if intro is not None else 0,
        "intro": intro is not None,
        "outro": outro is not None,
        "captions_offset_note": "Legendas SRT/VTT do corte principal começam em main_offset_us.",
    }
