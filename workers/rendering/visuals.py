"""Render trusted, silent visual replacements while retaining source audio/captions."""

import hashlib
from pathlib import Path
from uuid import uuid4

from workers.assets.editing import VisualCue
from workers.rendering.media import MediaError, MediaProbe


def prepare_visuals(cues, directory, runner, duration_us):
    if not isinstance(cues, tuple) or len(cues) > 3:
        raise MediaError("AI_VISUALS_INVALID", "Recursos visuais inválidos.")
    prepared, previous, total = [], -1, 0
    for cue in cues:
        if (
            not isinstance(cue, VisualCue)
            or type(cue.start_us) is not int
            or type(cue.end_us) is not int
            or not 0 <= cue.start_us < cue.end_us <= duration_us
            or cue.start_us < previous
            or cue.end_us - cue.start_us > 4_000_000
        ):
            raise MediaError("AI_VISUALS_INVALID", "Recursos visuais inválidos.")
        with Path(cue.path).open("rb") as stream:
            content = stream.read(32 * 1024**2 + 1)
        if len(content) > 32 * 1024**2 or hashlib.sha256(content).hexdigest() != cue.checksum:
            raise MediaError("AI_VISUAL_CHANGED", "O recurso visual aprovado foi alterado.")
        path = Path(directory) / f"visual-{uuid4().hex}.mp4"
        with path.open("xb") as stream:
            stream.write(content)
        metadata = MediaProbe(runner).inspect(path, max_duration_seconds=5)
        if (
            metadata["has_audio"]
            or metadata["width"] != 1080
            or metadata["height"] != 1920
            or metadata["video_codec"] != "h264"
            or metadata["duration_us"] + 35_000 < cue.end_us - cue.start_us
        ):
            raise MediaError("AI_VISUAL_INVALID", "Recurso visual incompatível.")
        prepared.append({"path": path, "metadata": metadata, "cue": cue})
        previous, total = cue.end_us, total + cue.end_us - cue.start_us
    if total > duration_us // 4:
        raise MediaError("AI_VISUALS_INVALID", "Recursos visuais excedem o limite do corte.")
    return prepared


def visual_filters(filters, prepared, *, first_input, canvas=(1080, 1920)):
    label = "joinedv"
    for index, item in enumerate(prepared):
        cue = item["cue"]
        resize = "" if canvas == (1080, 1920) else (
            f"scale={canvas[0]}:{canvas[1]}:force_original_aspect_ratio=decrease,"
            f"pad={canvas[0]}:{canvas[1]}:(ow-iw)/2:(oh-ih)/2:color=black,"
        )
        start, end = cue.start_us / 1e6, cue.end_us / 1e6
        filters.append(
            f"[{first_input + index}:{item['metadata']['video_stream_index']}]"
            f"trim=start=0:end={end - start:.6f},setpts=PTS-STARTPTS+{start:.6f}/TB,"
            f"fps=30,{resize}format=yuv420p[visual{index}]"
        )
        filters.append(
            f"[{label}][visual{index}]overlay=x=0:y=0:eof_action=pass:repeatlast=0:"
            f"enable='gte(t,{start:.6f})*lt(t,{end:.6f})'[visualjoined{index}]"
        )
        label = f"visualjoined{index}"
    return label
