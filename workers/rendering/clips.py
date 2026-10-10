"""Original interval renderer: canonical microseconds to verified vertical MP4."""

from __future__ import annotations

import math
import time
import uuid
from fractions import Fraction
from pathlib import Path

from workers.ai_editor.effects_registry import EffectsRegistry
from workers.ai_editor.specialized import ReframeAgent
from workers.captions import CaptionRenderer
from workers.reframing import crop_filter
from workers.rendering.edl import edit_decision_list, project_captions, project_times, project_turns
from workers.rendering.effects import (
    mix_sound_filters,
    prepare_sounds,
    validate_effects,
    video_effect_filter,
)
from workers.rendering.graph import bounded_graph_command
from workers.rendering.media import (
    FFmpegRunner,
    MediaError,
    MediaProbe,
    ProgressCallback,
    _destination,
    _source,
)
from workers.rendering.visuals import prepare_visuals, visual_filters


def filter_path(path: Path) -> str:
    """Escape an absolute local path for both FFmpeg option/filter parsers.

    This is not shell quoting: arguments are always passed as a list with
    shell=False. Slash paths work with libass on Windows too.
    """
    value = Path(path).resolve().as_posix()
    option = "".join("\\" + c if c in "\\:'" else c for c in value)
    return "".join("\\" + c if c in "\\'[],; " else c for c in option)


def _interval(start_us: object, end_us: object) -> tuple[int, int]:
    if (
        not isinstance(start_us, int)
        or isinstance(start_us, bool)
        or not isinstance(end_us, int)
        or isinstance(end_us, bool)
        or not 0 <= start_us < end_us <= 86_400_000_000
        or end_us - start_us > 300_000_000
    ):
        raise MediaError(
            "clip_interval_invalid", "O intervalo do clipe é inválido ou excede cinco minutos."
        )
    return start_us, end_us


def _music_options(music: dict | None) -> dict | None:
    if music is None:
        return None
    if not isinstance(music, dict) or set(music) - {"path", "volume", "offset_us", "ducking"}:
        raise MediaError("music_options_invalid", "As opções da trilha são inválidas.")
    volume, offset, ducking = (
        music.get("volume", 0.2),
        music.get("offset_us", 0),
        music.get("ducking", True),
    )
    if (
        not isinstance(music.get("path"), (str, Path))
        or isinstance(volume, bool)
        or not isinstance(volume, (int, float))
        or not math.isfinite(volume)
        or not 0 <= volume <= 1
        or not isinstance(offset, int)
        or isinstance(offset, bool)
        or not 0 <= offset <= 600_000_000
        or not isinstance(ducking, bool)
    ):
        raise MediaError("music_options_invalid", "As opções da trilha são inválidas.")
    return {
        "path": _source(music["path"]),
        "volume": float(volume),
        "offset_us": offset,
        "ducking": ducking,
    }


def _branding(value):
    """Validate optional brand overlays: an owned logo image, a name card and, when the motion
    worker rendered it, the animated name card that replaces the static one."""
    if value is None:
        return None, None, None
    if not isinstance(value, dict) or set(value) - {
        "watermark",
        "lower_third",
        "motion_lower_third",
    }:
        raise MediaError("BRANDING_INVALID", "Elementos de marca inválidos.")
    watermark = value.get("watermark")
    if watermark is not None:
        if (
            not isinstance(watermark, dict)
            or set(watermark) != {"path", "position", "opacity", "scale"}
            or watermark["position"] not in {"top_left", "top_right", "bottom_left", "bottom_right"}
            or type(watermark["opacity"]) is not float
            or not 0.2 <= watermark["opacity"] <= 1
            or type(watermark["scale"]) is not float
            or not 0.06 <= watermark["scale"] <= 0.25
        ):
            raise MediaError("BRANDING_INVALID", "Marca d'água inválida.")
        path = _source(watermark["path"])
        if (
            path.suffix.lower() not in {".png", ".jpg", ".jpeg"}
            or path.stat().st_size > 8 * 1024**2
        ):
            raise MediaError("BRANDING_INVALID", "Marca d'água inválida.")
        watermark = {**watermark, "path": path}
    motion = value.get("motion_lower_third")
    if motion is not None:
        if (
            not isinstance(motion, dict)
            or set(motion) != {"path", "duration_us"}
            or type(motion["duration_us"]) is not int
            or not 2_000_000 <= motion["duration_us"] <= 6_000_000
        ):
            raise MediaError("BRANDING_INVALID", "Lower third animado inválido.")
        path = _source(motion["path"])
        if path.suffix.lower() != ".mov" or path.stat().st_size > 128 * 1024**2:
            raise MediaError("BRANDING_INVALID", "Lower third animado inválido.")
        motion = {**motion, "path": path}
    return watermark, value.get("lower_third"), motion


def watermark_filter(watermark, index, canvas=(1080, 1920)):
    width = max(16, round(canvas[0] * watermark["scale"] / 2) * 2)
    return (
        f"[{index}:v]scale=w={width}:h=-2,format=rgba,"
        f"colorchannelmixer=aa={watermark['opacity']:.3f}[watermark]"
    )


def watermark_overlay(watermark, canvas=(1080, 1920)):
    # 6% safe margin, matching the caption/subject safe area.
    margin_x, margin_y = round(0.06 * canvas[0]), round(0.06 * canvas[1])
    x = str(margin_x) if watermark["position"].endswith("left") else f"main_w-overlay_w-{margin_x}"
    y = str(margin_y) if watermark["position"].startswith("top") else f"main_h-overlay_h-{margin_y}"
    return f"overlay=x={x}:y={y}:shortest=1:eof_action=pass"


def motion_overlay():
    # Full-frame transparent overlay from output t=0; after its last frame the video passes through.
    return "overlay=x=0:y=0:eof_action=pass"


def _edited_filters(
    metadata: dict,
    edl: dict,
    plan: dict,
    volume: float,
    music: dict | None,
    timing_audio: bool = False,
    voice_filter: str = "",
    voice_override_index: int | None = None,
    canvas=(1080, 1920),
) -> list[str]:
    """Crop at original time, then concatenate AV spans, then optionally mix music."""
    spans, origin = edl["intervals"], metadata["canonical_origin_us"]
    start = (origin + edl["source_start_us"]) / 1e6
    end = (origin + edl["source_end_us"]) / 1e6
    source_duration = (edl["source_end_us"] - edl["source_start_us"]) / 1e6
    output_duration, count = edl["output_duration_us"] / 1e6, len(spans)
    filters = [
        f"[0:{metadata['video_stream_index']}]trim=start={start:.6f}:end={end:.6f},"
        f"setpts=PTS-{start:.6f}/TB,scale=w='max(2,trunc(iw*sar/2)*2)':h=ih,setsar=1,"
        + crop_filter(plan, canvas)
        + f",split={count}"
        + "".join(f"[vs{i}]" for i in range(count))
    ]
    if metadata["has_audio"]:
        # Pad before splitting: even a retained span entirely before a delayed
        # audio stream has real silence and a finite duration for concat.
        filters.append(
            f"[0:{metadata['audio_stream_index']}]asetpts=PTS-{start:.6f}/TB,"
            "aresample=async=1:first_pts=0,aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={volume:.6f},apad,atrim=duration={source_duration:.6f},asplit={count}"
            + "".join(f"[as{i}]" for i in range(count))
        )
    for index, span in enumerate(spans):
        a = (span["source_start_us"] - edl["source_start_us"]) / 1e6
        b = (span["source_end_us"] - edl["source_start_us"]) / 1e6
        filters.append(f"[vs{index}]trim=start={a:.6f}:end={b:.6f},setpts=PTS-{a:.6f}/TB[v{index}]")
        if metadata["has_audio"]:
            filters.append(
                f"[as{index}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-{a:.6f}/TB[a{index}]"
            )
        else:
            # A silent timing stream keeps each video-only concat span at its
            # requested duration. It is discarded when music is also absent.
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.6f}[a{index}]")
    voice_label = (
        "discarded_voice"
        if voice_override_index is not None
        else "voice_raw"
        if voice_filter
        else "voice"
    )
    filters.append(
        "".join(f"[v{i}][a{i}]" for i in range(count))
        + f"concat=n={count}:v=1:a=1[joinedv][{voice_label}]"
    )
    if voice_override_index is not None:
        filters.append("[discarded_voice]anullsink")
        filters.append(
            f"[{voice_override_index}:a:0]atrim=duration={output_duration:.6f},asetpts=PTS-STARTPTS,"
            "aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={volume:.6f}," + (voice_filter + "," if voice_filter else "") + "anull[voice]"
        )
    elif voice_filter:
        filters.append(f"[voice_raw]{voice_filter}[voice]")
    if music is not None:
        music_start = (music["start_us"] + music["offset_us"]) / 1e6
        music_end = (music["start_us"] + music["duration_us"]) / 1e6
        filters.append(
            f"[1:{music['audio_stream_index']}]atrim=start={music_start:.6f}:end={music_end:.6f},"
            "asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={music['volume']:.6f},apad,atrim=duration={output_duration:.6f}[bed]"
        )
        if music["ducking"] and metadata["has_audio"]:
            filters.extend(
                [
                    "[voice]asplit=2[voice_mix][duck_key]",
                    "[bed][duck_key]sidechaincompress=threshold=0.015:ratio=8:attack=10:release=150:makeup=1:detection=rms:link=average[ducked]",
                ]
            )
            mix = "[voice_mix][ducked]"
        else:
            mix = "[voice][bed]"
        filters.append(
            mix + "amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:level=0:attack=5:release=50:latency=1,"
            f"atrim=duration={output_duration:.6f}[a]"
        )
    elif metadata["has_audio"] or timing_audio:
        filters.append(f"[voice]atrim=duration={output_duration:.6f}[a]")
    else:
        filters.append("[voice]anullsink")
    return filters


class ClipRenderer:
    def __init__(self, runner: FFmpegRunner, *, landmark_service=None, moment_settings=None):
        self.runner, self.probe = runner, MediaProbe(runner)
        self.landmark_service = landmark_service
        self.moment_settings = moment_settings

    def render_clip(
        self,
        source: Path,
        destination: Path,
        *,
        start_us: int,
        end_us: int,
        words: list[dict] | None = None,
        segments: list[dict] | None = None,
        style: str | dict = "Minimal",
        crop: dict | None = None,
        volume: float = 1,
        progress: ProgressCallback | None = None,
        timeout: float | None = None,
        keep_intervals: list[dict] | None = None,
        music: dict | None = None,
        effects=None,
        sounds: tuple = (),
        visuals: tuple = (),
        creative_effects=None,
        audio_processing=None,
        subject_visual=None,
        voice_override: Path | None = None,
        color_lut: Path | None = None,
        smart_captions: dict | None = None,
        speaker_turns: list[dict] | None = None,
        preview_width: int | None = None,
        branding: dict | None = None,
        output_format: str | None = None,
        moment_timeline=None,
        moment_layout=None,
        commercial_watermark: bool = False,
    ) -> dict:
        start_us, end_us = _interval(start_us, end_us)
        if type(commercial_watermark) is not bool:
            raise MediaError("WATERMARK_INVALID", "Configuração de marca d'água inválida.")
        moment_plan = None
        if moment_timeline is not None:
            from backend.schemas.moments import MomentTimeline

            moment_plan = MomentTimeline.model_validate(moment_timeline)
        if moment_layout is not None:
            from backend.schemas.moments import MomentLayout

            moment_layout = MomentLayout.model_validate(moment_layout).model_dump(mode="json")
        edl = edit_decision_list(start_us, end_us, keep_intervals)
        effects = validate_effects(effects, edl["output_duration_us"])
        try:
            creative_filter = EffectsRegistry().filter(creative_effects, edl["output_duration_us"])
        except ValueError:
            raise MediaError("AI_EFFECTS_INVALID", "Efeitos criativos inválidos.") from None
        if (
            isinstance(volume, bool)
            or not isinstance(volume, (int, float))
            or not math.isfinite(volume)
            or not 0 <= volume <= 4
        ):
            raise MediaError("clip_volume_invalid", "O volume precisa estar entre zero e quatro.")
        from workers.rendering.audio_processing import processing_filter

        try:
            voice_filter = processing_filter(audio_processing, edl, volume=volume)
        except ValueError:
            raise MediaError("AUDIO_PROCESSING_INVALID", "Plano de áudio inválido.") from None
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise MediaError("clip_timeout_invalid", "O limite de tempo do render é inválido.")
        previous_deadline = self.runner.total_deadline
        if timeout is not None:
            deadline = time.monotonic() + timeout
            self.runner.total_deadline = (
                min(deadline, previous_deadline) if previous_deadline else deadline
            )
        try:
            with self.runner.total_budget():
                target = destination
                if moment_plan is not None and moment_plan.items:
                    target = Path(destination).parent / ("moment-base-" + uuid.uuid4().hex + ".mp4")
                result = self._render(
                    source,
                    target,
                    start_us,
                    end_us,
                    words,
                    segments,
                    style,
                    crop,
                    float(volume),
                    progress,
                    edl,
                    keep_intervals is not None or effects is not None or bool(visuals),
                    music,
                    effects,
                    sounds,
                    visuals,
                    creative_filter,
                    voice_filter,
                    subject_visual,
                    voice_override,
                    color_lut,
                    smart_captions,
                    speaker_turns,
                    preview_width,
                    branding,
                    output_format,
                    commercial_watermark and not (moment_plan is not None and moment_plan.items),
                    moment_layout,
                )
                if moment_plan is not None and moment_plan.items:
                    from workers.rendering.moments import render_moments

                    result = render_moments(
                        result,
                        destination,
                        moment_plan,
                        self.runner,
                        settings=self.moment_settings,
                        commercial_watermark=commercial_watermark,
                    )
                return result
        finally:
            self.runner.total_deadline = previous_deadline

    def _render(
        self,
        source,
        destination,
        start_us,
        end_us,
        words,
        segments,
        style,
        crop,
        volume,
        progress,
        edl,
        edited,
        music,
        effects,
        sounds,
        visuals,
        creative_filter,
        voice_filter,
        subject_visual,
        voice_override,
        color_lut,
        smart_captions=None,
        speaker_turns=None,
        preview_width=None,
        branding=None,
        output_format=None,
        commercial_watermark=False,
        moment_layout=None,
    ):
        watermark, lower_third, motion = _branding(branding)
        if preview_width not in (None, 360, 540):
            raise MediaError("PREVIEW_SIZE_INVALID", "A prévia aceita 360p ou 540p.")
        # Low-resolution preview: same graph and captions, scaled at the very end.
        from backend.schemas.output import output_size

        try:
            canvas = output_size(output_format)
        except ValueError:
            raise MediaError("OUTPUT_FORMAT_INVALID", "Formato de saída inválido.") from None
        size = (
            canvas
            if preview_width is None
            else (preview_width, round(preview_width * canvas[1] / canvas[0] / 2) * 2)
        )
        downscale = "" if preview_width is None else f",scale={size[0]}:{size[1]}:flags=bilinear"
        commercial_filter = ""
        if commercial_watermark:
            from workers.captions.renderer import FONT_DIRECTORY

            commercial_filter = (
                "drawtext=fontfile="
                + filter_path(FONT_DIRECTORY / "Poppins-Regular.ttf")
                + f":text='ClipStudio':fontcolor=white@0.8:fontsize={round(canvas[0] * 0.026)}:x=w-tw-w*.04:y=h-th-h*.04:box=1:boxcolor=black@0.3:boxborderw=8,"
            )
        source = _source(source)
        destination = _destination(destination, source)
        if destination.suffix.lower() != ".mp4":
            raise MediaError("clip_destination_invalid", "A saída do clipe deve ser MP4.")
        metadata = self.probe.inspect(source)
        color_filter = ""
        if color_lut is not None:
            color_lut = _source(color_lut)
            if color_lut.suffix.lower() != ".cube" or color_lut.stat().st_size > 4 * 1024 * 1024:
                raise MediaError("COLOR_LUT_INVALID", "A transformação de cor é inválida.")
            color_filter = "lut3d=file=" + filter_path(color_lut) + ":interp=trilinear,"
        if voice_override is not None:
            import wave

            voice_override = _source(voice_override)
            try:
                with wave.open(str(voice_override), "rb") as voice:
                    valid = (
                        metadata["has_audio"]
                        and voice.getframerate() == 48000
                        and voice.getsampwidth() == 2
                        and voice.getnchannels() in {1, 2}
                        and abs(voice.getnframes() / 48000 - edl["output_duration_us"] / 1e6)
                        < 0.002
                    )
            except (wave.Error, OSError):
                valid = False
            if not valid:
                raise MediaError(
                    "VOICE_OVERRIDE_INVALID", "O áudio processado perdeu seu alinhamento."
                )
        if end_us > metadata["duration_us"] + 35_000:
            raise MediaError("clip_interval_invalid", "O intervalo excede a duração do vídeo.")
        music_options = _music_options(music)
        music_metadata = None
        warnings = []
        if music_options is not None:
            from workers.rendering.music import inspect_music

            music_options.update(
                inspect_music(music_options["path"], self.runner, progress=progress)
            )
            if music_options["offset_us"] >= music_options["duration_us"]:
                raise MediaError(
                    "music_offset_invalid", "A posição inicial excede a duração da trilha."
                )
            music_metadata = {
                key: music_options[key]
                for key in (
                    "duration_us",
                    "offset_us",
                    "volume",
                    "ducking",
                    "codec",
                    "sample_rate",
                    "channels",
                )
            }
            if music_options.get("rhythm"):
                music_metadata["rhythm"] = music_options["rhythm"]
            music_metadata["audible_duration_us"] = min(
                edl["output_duration_us"], music_options["duration_us"] - music_options["offset_us"]
            )
            if music_options["ducking"] and not metadata["has_audio"]:
                warnings.append("MUSIC_DUCKING_NO_SOURCE_AUDIO")
        sound_inputs = prepare_sounds(
            sounds, destination.parent, self.runner, edl["output_duration_us"]
        )
        visual_inputs = prepare_visuals(
            visuals, destination.parent, self.runner, edl["output_duration_us"]
        )
        expected_audio = metadata["has_audio"] or music_options is not None or bool(sound_inputs)
        # Detector frames are decoded only by the protocol-restricted runner.
        # The renderer selects the actual non-cover stream index.
        plan = ReframeAgent(self.runner, landmark_service=self.landmark_service).plan(
            source, metadata, start_us=start_us, end_us=end_us, crop=crop, progress=progress
        )
        if moment_layout is not None:
            plan["warnings"] = sorted(set(plan["warnings"] + moment_layout["warnings"]))
            if moment_layout["mode"] != "face_hold":
                plan = {
                    **plan,
                    "mode": moment_layout["mode"],
                    "regions": moment_layout["regions"],
                    "method": moment_layout["provider"],
                    "confidence": moment_layout["confidence"],
                }
        subject_layout = None
        if subject_visual is not None:
            from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent

            rotation = abs(metadata.get("rotation_degrees", 0)) % 360
            sar_value = str(metadata.get("sample_aspect_ratio") or "1:1")
            sar = Fraction("1" if sar_value in {"N/A", "0:1"} else sar_value.replace(":", "/"))
            if rotation not in {0, 90, 180, 270} or sar <= 0:
                warnings.append("SUBJECT_LAYOUT_DISPLAY_GEOMETRY_UNVERIFIED")
            else:
                display_width, display_height = metadata["width"], metadata["height"]
                if rotation in {90, 270}:
                    display_width, display_height, sar = display_height, display_width, 1 / sar
                display_width = max(2, math.floor(display_width * sar / 2) * 2)
                subject_layout = SubjectAwareLayoutAgent().configure(
                    style,
                    subject_visual,
                    plan,
                    source_width=display_width,
                    source_height=display_height,
                    start_us=start_us,
                    end_us=end_us,
                    canvas=canvas,
                )
                style = subject_layout.style
                warnings.extend(subject_layout.warnings)
        caption_renderer = CaptionRenderer()
        caption_directory = destination.parent / ("c" + uuid.uuid4().hex)
        smart_kwargs = {}
        if smart_captions is not None:
            regions = [
                {k: r[k] for k in ("time_us", "kind", "x", "y", "width", "height")}
                for r in (subject_layout.model_dump()["observed_regions"] if subject_layout else [])
            ]
            turns = list(speaker_turns or [])
            if edited:
                regions, turns = project_times(edl, regions), project_turns(edl, turns)
            smart_kwargs = {
                "smart": smart_captions,
                "speaker_turns": turns,
                "subject_regions": regions,
            }
        if edited:
            words, segments, caption_warnings = project_captions(edl, words, segments)
            warnings.extend(caption_warnings)
        captions = caption_renderer.write(
            caption_directory,
            canvas=canvas,
            start_us=0 if edited else start_us,
            end_us=edl["output_duration_us"] if edited else end_us,
            words=words,
            segments=segments,
            style=style,
            breaks_us=[span["output_start_us"] for span in edl["intervals"][1:]]
            if edited
            else None,
            emphasis=[
                {"start_us": e.start_us, "end_us": e.end_us, "text": e.text}
                for e in effects.items
                if e.type == "caption_emphasis"
            ]
            if effects
            else None,
            **smart_kwargs,
            **({"lower_third": lower_third} if lower_third and motion is None else {}),
        )
        self.runner._remaining_timeout()
        duration_seconds = edl["output_duration_us"] / 1e6
        absolute_start = (metadata["canonical_origin_us"] + start_us) / 1e6
        absolute_end = (metadata["canonical_origin_us"] + end_us) / 1e6
        # copyts retains the canonical video origin. A/V filters use the same
        # absolute start so a delayed audio stream becomes leading silence.
        arguments = [
            self.runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-copyts",
        ]
        if progress:
            arguments.extend(["-progress", "pipe:1", "-nostats"])
        # Seek a little earlier; trim remains authoritative at the requested
        # absolute PTS and does not depend on keyframe-seek accuracy.
        # Input -ss is explicitly relative to the container start; copyts
        # retains absolute stream PTS for trim. This also handles an audio
        # stream whose container origin precedes the canonical video origin.
        container_origin = (metadata["format_start_us"] or 0) / 1e6
        seek = max(0, absolute_start - container_origin - 2)
        arguments.extend(
            [
                "-protocol_whitelist",
                "file,pipe",
                "-seek_timestamp",
                "0",
                "-ss",
                f"{seek:.6f}",
                "-i",
                str(source),
            ]
        )
        if music_options is not None:
            arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(music_options["path"])])
        for sound in sound_inputs:
            arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(sound["path"])])
        for visual in visual_inputs:
            arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(visual["path"])])
        voice_override_index = None
        if voice_override is not None:
            voice_override_index = (
                1 + int(music_options is not None) + len(sound_inputs) + len(visual_inputs)
            )
            arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(voice_override)])
        watermark_index = None
        if watermark is not None:
            watermark_index = (
                1
                + int(music_options is not None)
                + len(sound_inputs)
                + len(visual_inputs)
                + int(voice_override is not None)
            )
            arguments.extend(
                [
                    "-protocol_whitelist",
                    "file,pipe",
                    "-loop",
                    "1",
                    "-framerate",
                    "30",
                    "-i",
                    str(watermark["path"]),
                ]
            )
        motion_index = None
        if motion is not None:
            motion_index = (
                1
                + int(music_options is not None)
                + len(sound_inputs)
                + len(visual_inputs)
                + int(voice_override is not None)
                + int(watermark is not None)
            )
            arguments.extend(["-protocol_whitelist", "file,pipe", "-i", str(motion["path"])])
        video_filter = (
            f"[0:{metadata['video_stream_index']}]trim=start={absolute_start:.6f}:end={absolute_end:.6f},"
            "setpts=PTS-STARTPTS,scale=w='max(2,trunc(iw*sar/2)*2)':h=ih,setsar=1,"
            + crop_filter(plan, canvas)
            + ",fps=30,format=yuv420p,"
            + color_filter
            + commercial_filter
            + "ass=filename="
            + filter_path(Path(captions["paths"]["ass"]))
            + ":fontsdir="
            + filter_path(caption_renderer.font_directory)
            + downscale
            + "[v]"
        )
        filters = [video_filter]
        if metadata["has_audio"]:
            filters.append(
                f"[0:{metadata['audio_stream_index']}]atrim=start={absolute_start:.6f}:end={absolute_end:.6f},"
                f"asetpts=PTS-{absolute_start:.6f}/TB,aresample=async=1:first_pts=0,volume={volume:.6f},"
                f"apad,atrim=duration={duration_seconds:.6f}[a]"
            )
        if (
            edited
            or music_options is not None
            or sound_inputs
            or visual_inputs
            or creative_filter
            or voice_filter
            or voice_override is not None
            or color_filter
            or watermark is not None
            or motion is not None
        ):
            filters = _edited_filters(
                metadata,
                edl,
                plan,
                volume,
                music_options,
                bool(sound_inputs),
                voice_filter,
                voice_override_index,
                canvas,
            )
            filters = mix_sound_filters(
                filters,
                sound_inputs,
                first_input=2 if music_options else 1,
                duration_us=edl["output_duration_us"],
            )
            video_label = visual_filters(
                filters,
                visual_inputs,
                first_input=(2 if music_options else 1) + len(sound_inputs),
                canvas=canvas,
            )
            graded = (
                f"[{video_label}]fps=30,"
                + video_effect_filter(effects, canvas)
                + creative_filter
                + color_filter
                + "format=yuv420p,"
            )
            if watermark is not None:
                # The logo sits above effects/grade and below captions.
                filters.append(graded[:-1] + "[prewatermark]")
                filters.append(watermark_filter(watermark, watermark_index, canvas))
                graded = (
                    "[prewatermark][watermark]"
                    + watermark_overlay(watermark, canvas)
                    + ",format=yuv420p,"
                )
            if motion is not None:
                # The animated lower third sits where the static one would: above the logo,
                # below the captions.
                filters.append(graded[:-1] + "[premotion]")
                motion_label = f"{motion_index}:v"
                if canvas != (1080, 1920):
                    filters.append(f"[{motion_label}]scale={canvas[0]}:{canvas[1]}[motion_canvas]")
                    motion_label = "motion_canvas"
                graded = f"[premotion][{motion_label}]" + motion_overlay() + ",format=yuv420p,"
            filters.append(
                graded
                + commercial_filter
                + "ass=filename="
                + filter_path(Path(captions["paths"]["ass"]))
                + ":fontsdir="
                + filter_path(caption_renderer.font_directory)
                + downscale
                + "[v]"
            )
        arguments.extend(["-filter_complex", ";".join(filters)])
        arguments.extend(["-map", "[v]"])
        if expected_audio:
            arguments.extend(["-map", "[a]", "-c:a", "aac", "-b:a", "128k", "-ar", "48000"])
        else:
            arguments.append("-an")
        arguments.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast" if preview_width is None else "ultrafast",
                "-crf",
                "20" if preview_width is None else "28",
                "-pix_fmt",
                "yuv420p",
                "-t",
                f"{duration_seconds:.6f}",
                "-movflags",
                "+faststart",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-f",
                "mp4",
                str(destination),
            ]
        )
        arguments = bounded_graph_command(self.runner, arguments, caption_directory)
        self.runner._run(arguments, code="clip_render_failed", phase="render", progress=progress)
        output = self.probe.inspect(destination, max_duration_seconds=301)
        try:
            fps = Fraction(output["avg_frame_rate"])
        except (ValueError, TypeError, ZeroDivisionError):
            fps = Fraction(0)
        if (
            (output["width"], output["height"]) != size
            or fps != 30
            or output["video_codec"] != "h264"
            or output["has_audio"] != expected_audio
            or (output["has_audio"] and output["audio_codec"] != "aac")
            or abs(output["duration_us"] - edl["output_duration_us"]) > 70_000
        ):
            raise MediaError(
                "clip_output_invalid",
                "O clipe gerado não corresponde ao formato e intervalo solicitados.",
            )
        self.runner.decode(
            destination,
            video_stream_index=output["video_stream_index"],
            audio_stream_index=output["audio_stream_index"],
        )
        return {
            "path": str(destination),
            "metadata": output,
            "width": output["width"],
            "height": output["height"],
            "duration_us": output["duration_us"],
            "output_duration_us": edl["output_duration_us"],
            "edit_decision_list": edl,
            "source_intervals": [
                {"start_us": span["source_start_us"], "end_us": span["source_end_us"]}
                for span in edl["intervals"]
            ],
            "music": music_metadata,
            "crop_track": plan,
            "captions": captions,
            "caption_paths": captions["paths"],
            "source_interval": {
                "start_us": start_us,
                "end_us": end_us,
                "source_origin_us": metadata["canonical_origin_us"],
                "absolute_start_us": metadata["canonical_origin_us"] + start_us,
                "output_origin_us": 0,
            },
            "warnings": sorted(set(plan["warnings"] + captions["warnings"] + warnings)),
            **({"preview": {"width": size[0], "height": size[1]}} if preview_width else {}),
            **(
                {"subject_layout": subject_layout.model_dump(mode="json")} if subject_layout else {}
            ),
            **({"commercial_watermark": True} if commercial_watermark else {}),
            **({"moment_layout": moment_layout} if moment_layout is not None else {}),
        }


def render_clip(
    source: Path,
    destination: Path,
    *,
    ffmpeg_path="ffmpeg",
    ffprobe_path="ffprobe",
    timeout=300,
    **options,
) -> dict:
    """Convenience entry point; each render owns one runner/deadline."""
    return ClipRenderer(FFmpegRunner(ffmpeg_path, ffprobe_path, timeout)).render_clip(
        source, destination, timeout=timeout, **options
    )
