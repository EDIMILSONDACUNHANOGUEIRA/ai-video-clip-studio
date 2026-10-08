"""Generate bounded filters from typed output effects; text never becomes code."""

import hashlib
from pathlib import Path
from uuid import uuid4

from workers.ai_editor.compiler import SoundCue, TimelineEffects
from workers.rendering.media import MediaError
from workers.rendering.music import inspect_music


def _zoom_term(effect):
    start, end = effect.start_us / 1e6, effect.end_us / 1e6
    gate = f"gte(in_time,{start:.6f})*lt(in_time,{end:.6f})"
    if not getattr(effect, "ramp_us", 0):
        return f"+{effect.scale - 1:.6f}*{gate}"
    # Smoothstep ease-in at the start and ease-out at the end of the zoom.
    ramp = effect.ramp_us / 1e6
    u = f"min(clip((in_time-{start:.6f})/{ramp:.6f},0,1),clip(({end:.6f}-in_time)/{ramp:.6f},0,1))"
    return f"+{effect.scale - 1:.6f}*{gate}*{u}*{u}*(3-2*{u})"


def video_effect_filter(effects, canvas=(1080, 1920)):
    if effects is None:
        return ""
    zooms = [e for e in effects.items if e.type == "zoom"]
    filters = []
    if zooms:
        expression = "1" + "".join(_zoom_term(e) for e in zooms)
        filters.append(
            f"zoompan=z='{expression}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={canvas[0]}x{canvas[1]}:fps=30"
        )
    for effect in effects.items:
        if effect.type != "transition":
            continue
        start, end = effect.start_us / 1e6, effect.end_us / 1e6
        middle, half = (start + end) / 2, (end - start) / 2
        filters.extend(
            [
                f"fade=t=out:st={start:.6f}:d={half:.6f}:enable='between(t,{start:.6f},{middle:.6f})'",
                f"fade=t=in:st={middle:.6f}:d={half:.6f}:enable='between(t,{middle:.6f},{end:.6f})'",
            ]
        )
    return "".join(f + "," for f in filters)


def validate_effects(effects, duration_us):
    if effects is None:
        return None
    if not isinstance(effects, TimelineEffects):
        raise MediaError("AI_EFFECTS_INVALID", "Efeitos de edição inválidos.")
    try:
        validated = TimelineEffects.model_validate(effects.model_dump())
        if validated.duration_us != duration_us:
            raise ValueError("Output duration mismatch")
        return validated
    except ValueError:
        raise MediaError("AI_EFFECTS_INVALID", "Efeitos de edição inválidos.") from None


def prepare_sounds(cues, directory, runner, duration_us):
    """Snapshot verified bytes in this attempt so FFmpeg sees the approved WAV."""
    if not isinstance(cues, tuple) or len(cues) > 3:
        raise MediaError("AI_SOUNDS_INVALID", "Efeitos sonoros inválidos.")
    result, previous = [], -5_000_000
    for cue in cues:
        if (
            not isinstance(cue, SoundCue)
            or type(cue.start_us) is not int
            or type(cue.end_us) is not int
            or not 0 <= cue.start_us < cue.end_us <= duration_us
            or cue.start_us - previous < 5_000_000
            or type(cue.volume) is not float
            or not 0 < cue.volume <= 0.12
        ):
            raise MediaError("AI_SOUNDS_INVALID", "Efeitos sonoros inválidos.")
        try:
            with Path(cue.sound.path).open("rb") as stream:
                content = stream.read(5 * 1024**2 + 1)
            if (
                len(content) > 5 * 1024**2
                or hashlib.sha256(content).hexdigest() != cue.sound.checksum
            ):
                raise ValueError("Changed sound")
            path = Path(directory) / f"sfx-{uuid4().hex}.wav"
            with path.open("xb") as stream:
                stream.write(content)
            metadata = inspect_music(path, runner)
            if not 10_000 <= metadata["duration_us"] <= 2_000_000:
                raise ValueError("Sound duration")
        except (OSError, ValueError):
            raise MediaError(
                "AI_SOUND_CHANGED", "O som local aprovado ficou indisponível."
            ) from None
        result.append({"path": path, "metadata": metadata, "cue": cue})
        previous = cue.start_us
    return result


def mix_sound_filters(filters, sounds, *, first_input, duration_us):
    if not sounds:
        return filters
    filters = [f.replace("[a]", "[baseaudio]") for f in filters]
    for index, sound in enumerate(sounds):
        cue, metadata = sound["cue"], sound["metadata"]
        seconds = min(metadata["duration_us"], cue.end_us - cue.start_us) / 1e6
        offset = round(cue.start_us * 48000 / 1e6)
        filters.append(
            f"[{first_input + index}:{metadata['audio_stream_index']}]"
            "asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=duration={seconds:.6f},volume={cue.volume:.6f},"
            f"afade=t=in:st=0:d=0.005,afade=t=out:st={max(0, seconds - 0.02):.6f}:d=0.02,"
            f"adelay={offset}S:all=1[sfx{index}]"
        )
    filters.append(
        "[baseaudio]"
        + "".join(f"[sfx{i}]" for i in range(len(sounds)))
        + f"amix=inputs={len(sounds) + 1}:duration=first:normalize=0:dropout_transition=0,"
        "alimiter=limit=0.95:level=0:latency=1," + f"atrim=duration={duration_us / 1e6:.6f}[a]"
    )
    return filters
