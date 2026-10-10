"""Closed moment catalog, rendered locally after the legacy graph. No caller expressions."""

from pathlib import Path
from uuid import uuid4

from backend.schemas.moments import MomentTimeline
from workers.captions.renderer import CaptionRenderer, _stamp, ass_text
from workers.rendering.graph import bounded_graph_command
from workers.rendering.media import MediaError, MediaProbe, _destination, _source
from workers.rendering.moment_timing import project_output_intervals, temporal_map


def _sticker(directory, name, side):
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = max(2, side // 16)
    draw.ellipse(
        (margin, margin, side - margin, side - margin),
        fill=(186, 245, 106, 255),
        outline=(17, 20, 24, 255),
        width=margin,
    )
    for x in (0.34, 0.66):
        draw.ellipse(
            (
                int(side * x) - margin,
                int(side * 0.35) - margin,
                int(side * x) + margin,
                int(side * 0.35) + margin,
            ),
            fill=(17, 20, 24, 255),
        )
    if name == "smile":
        draw.arc(
            (int(side * 0.25), int(side * 0.37), int(side * 0.75), int(side * 0.77)),
            5,
            175,
            fill=(17, 20, 24, 255),
            width=margin,
        )
    elif name == "surprise":
        draw.ellipse(
            (int(side * 0.4), int(side * 0.54), int(side * 0.6), int(side * 0.8)),
            fill=(17, 20, 24, 255),
        )
    else:
        draw.polygon(
            [(side // 2, side // 2), (side // 3, side * 3 // 4), (side * 2 // 3, side * 3 // 4)],
            fill=(17, 20, 24, 255),
        )
    path = directory / f"original-{name}-{uuid4().hex}.png"
    image.save(path, "PNG")
    return path


def _overlay_ass(directory, operations, mapping, width, height):
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Moment,Poppins,{max(18, round(width * 0.048))},&H00FFFFFF,&H00FFFFFF,&H00141414,&H80141414,-1,0,0,0,100,100,0,0,1,3,1,8,40,40,30,1",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for operation in operations:
        if not operation.text:
            continue
        y = 0.1 if operation.name == "hook" else 0.68 if operation.name == "cta" else 0.35
        size = max(20, round(width * (0.06 if operation.name == "keyword" else 0.048)))
        position = (
            "{\\an5\\pos("
            + str(width // 2)
            + ","
            + str(round(height * y))
            + f")\\fs{size}\\fad(60,60)"
            + "}"
        )
        for a, b in project_output_intervals(mapping, operation.start_us, operation.end_us):
            header.append(
                f"Dialogue: 5,{_stamp(a, ass=True)},{_stamp(b, ass=True)},Moment,,0,0,0,,{position}{ass_text(operation.text)}"
            )
    path = directory / "moment-overlays.ass"
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(header) + "\n")
    return path


def _retime_captions(result, mapping, directory):
    """Retiming sidecars follows the same AV map. Burned word animation moves with its frame."""
    import re

    paths = {}
    for kind, original in result["caption_paths"].items():
        content = Path(original).read_text(encoding="utf-8")
        path = directory / ("captions." + kind)
        if kind == "ass":
            output = []
            for line in content.splitlines():
                if not line.startswith("Dialogue:"):
                    output.append(line)
                    continue
                fields = line.split(",", 9)

                def parse(stamp):
                    h, m, s = stamp.split(":")
                    return round((int(h) * 3600 + int(m) * 60 + float(s)) * 1e6)

                for a, b in project_output_intervals(mapping, parse(fields[1]), parse(fields[2])):
                    value = list(fields)
                    value[1], value[2] = _stamp(a, ass=True), _stamp(b, ass=True)
                    # Absolute event timing is retimed. Inline karaoke remains in frame order;
                    # exported ASS warns that its relative animation needs manual review.
                    output.append(",".join(value))
            text = "\n".join(output) + "\n"
        else:
            pattern = r"(\d{2}:\d{2}:\d{2}[,.]\d{3}) --> (\d{2}:\d{2}:\d{2}[,.]\d{3})"
            blocks, count = [], 0

            def parse(stamp):
                h, m, s = stamp.replace(",", ".").split(":")
                return round((int(h) * 3600 + int(m) * 60 + float(s)) * 1e6)

            for block in content.split("\n\n"):
                match = re.search(pattern, block)
                if not match:
                    continue
                body = block[match.end() :].strip()
                for a, b in project_output_intervals(mapping, parse(match[1]), parse(match[2])):
                    count += 1
                    timing = f"{_stamp(a, vtt=kind == 'vtt')} --> {_stamp(b, vtt=kind == 'vtt')}"
                    blocks.append((f"{count}\n" if kind == "srt" else "") + timing + "\n" + body)
            text = ("WEBVTT\n\n" if kind == "vtt" else "") + "\n\n".join(blocks) + "\n"
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        paths[kind] = str(path)
    result["caption_paths"] = paths
    result["captions"] = {**result["captions"], "paths": paths}
    if any(span["rate"] != 1 for span in mapping["spans"]):
        result["warnings"].append("ASS_RELATIVE_KARAOKE_TIMING_REQUIRES_REVIEW_AFTER_RETIME")


def render_moments(
    result, destination, timeline, runner, *, settings=None, commercial_watermark=False
):
    """A second explicit opt-in graph. Default renders never call this function."""
    from workers.rendering.clips import filter_path

    timeline = MomentTimeline.model_validate(
        timeline.model_dump() if hasattr(timeline, "model_dump") else timeline
    )
    if timeline.duration_us != result["output_duration_us"]:
        raise MediaError("MOMENT_TIMELINE_INVALID", "O plano de momentos não corresponde ao clipe.")
    source = _source(Path(result["path"]))
    destination = _destination(destination, source)
    directory = destination.parent / ("moments-" + uuid4().hex)
    directory.mkdir(mode=0o700)
    mapping = temporal_map(timeline)
    width, height = result["width"], result["height"]
    audio = result["metadata"]["has_audio"]
    arguments = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(source),
    ]
    filters, current, audio_label = [], "timedv", "timeda"
    interpolation_report = {
        "requested": timeline.interpolation_requested,
        "applied": False,
        "code": "NOT_REQUESTED"
        if not timeline.interpolation_requested
        else "NO_SLOW_REPLAY_SELECTED",
    }
    interpolated_inputs = {}
    if timeline.interpolation_requested:
        from workers.rendering.rife_replay import prepare_rife_replay

        for index, span in enumerate(mapping["spans"]):
            if not span["replay"] or span["rate"] != 0.5:
                continue
            pattern, interpolation_report = prepare_rife_replay(
                source, span, directory, runner, settings
            )
            if pattern is not None:
                input_index = arguments.count("-i")
                arguments.extend(
                    ["-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(pattern)]
                )
                interpolated_inputs[index] = input_index
    count = len(mapping["spans"])
    filters.append(f"[0:v]split={count}" + "".join(f"[vs{i}]" for i in range(count)))
    if audio:
        filters.append(f"[0:a]asplit={count}" + "".join(f"[as{i}]" for i in range(count)))
    for index, span in enumerate(mapping["spans"]):
        a, b = span["base_start_us"] / 1e6, span["base_end_us"] / 1e6
        length = (span["output_end_us"] - span["output_start_us"]) / 1e6
        rate = span["rate"]
        visual = f"[vs{index}]trim=start={a:.6f}:end={b:.6f},setpts=(PTS-STARTPTS)/{rate:.6f}"
        if index in interpolated_inputs:
            # Consume the unused split output while keeping all other spans on the exact base map.
            filters.append(f"[vs{index}]nullsink")
            visual = (
                f"[{interpolated_inputs[index]}:v]trim=duration={length:.6f},setpts=PTS-STARTPTS"
            )
        if span["freeze"]:
            visual = f"[vs{index}]trim=start={a:.6f}:end={min(b, a + 1 / 30):.6f},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={length:.6f},trim=duration={length:.6f}"
        filters.append(visual + f",fps=30,setsar=1[v{index}]")
        if audio:
            filters.append(
                f"[as{index}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-STARTPTS,atempo={rate:.6f},apad,atrim=duration={length:.6f}[a{index}]"
            )
    filters.append(
        "".join(f"[v{i}]" + (f"[a{i}]" if audio else "") for i in range(count))
        + f"concat=n={count}:v=1:a={int(audio)}[timedv]"
        + ("[timeda]" if audio else "")
    )
    applied, skipped = [], []
    for index, effect in enumerate(timeline.items):
        if effect.name in {"slow_replay", "speed_ramp", "freeze_text", "loop"}:
            applied.append(
                {
                    "operation": index,
                    "name": effect.name,
                    "provider": "fixed_av_map",
                    "evidence": effect.evidence,
                }
            )
        windows = project_output_intervals(mapping, effect.start_us, effect.end_us)
        enabled = "+".join(f"gte(t,{a / 1e6:.6f})*lt(t,{b / 1e6:.6f})" for a, b in windows)
        if effect.name in {"flash", "flash_transition"}:
            filters.append(
                f"[{current}]eq=brightness={min(0.12, effect.strength):.6f}:enable='{enabled}'[mv{index}]"
            )
            current = f"mv{index}"
        elif effect.name == "glitch":
            filters.append(
                f"[{current}]rgbashift=rh=5:bh=-5:edge=smear:enable='{enabled}',noise=alls=8:allf=t:enable='{enabled}'[mv{index}]"
            )
            current = f"mv{index}"
        elif effect.name in {"punch_in", "shake", "whip"}:
            margin = max(
                2,
                round(min(width, height) * (0.04 if effect.name == "punch_in" else 0.015) / 2) * 2,
            )
            x = str(margin) if effect.name == "punch_in" else f"{margin}+{margin}*sin(95*t)"
            y = (
                str(margin)
                if effect.name in {"punch_in", "whip"}
                else f"{margin}+{margin}*cos(79*t)"
            )
            extra = ",gblur=sigma=2" if effect.name == "whip" else ""
            filters.extend(
                [
                    f"[{current}]split=2[mb{index}][me{index}]",
                    f"[me{index}]crop={width - 2 * margin}:{height - 2 * margin}:x='{x}':y='{y}',scale={width}:{height}{extra}[mp{index}]",
                    f"[mb{index}][mp{index}]overlay=0:0:enable='{enabled}'[mv{index}]",
                ]
            )
            current = f"mv{index}"
        elif effect.name == "progress":
            filters.extend(
                [
                    f"color=c=0xBAF56A:s={width}x8:r=30:d={mapping['output_duration_us'] / 1e6:.6f}[mp{index}]",
                    f"[{current}][mp{index}]overlay=x='-w+w*min(1,t/{mapping['output_duration_us'] / 1e6:.6f})':y=H-h[mv{index}]",
                ]
            )
            current = f"mv{index}"
        elif effect.name == "reaction":
            side = max(40, round(width * 0.12))
            sticker = _sticker(directory, effect.reaction, side)
            input_index = arguments.count("-i")
            arguments.extend(["-loop", "1", "-protocol_whitelist", "file,pipe", "-i", str(sticker)])
            filters.append(
                f"[{current}][{input_index}:v]overlay=x=W-w-W*.08:y=H*.22:enable='{enabled}':shortest=1[mv{index}]"
            )
            current = f"mv{index}"
        elif effect.name == "profanity_beep":
            if not audio:
                skipped.append(
                    {"operation": index, "name": effect.name, "code": "SOURCE_AUDIO_UNAVAILABLE"}
                )
                continue
            tone = f"tone{index}"
            filters.append(
                f"sine=frequency=1000:sample_rate=48000:duration={mapping['output_duration_us'] / 1e6:.6f},aformat=channel_layouts=stereo,volume='if({enabled},0.8,0)':eval=frame[{tone}]"
            )
            filters.append(f"[{audio_label}]volume='if({enabled},0,1)':eval=frame[muted{index}]")
            filters.append(
                f"[muted{index}][{tone}]amix=inputs=2:duration=first:normalize=0[ma{index}]"
            )
            audio_label = f"ma{index}"
        elif effect.name == "waveform":
            if not audio:
                skipped.append(
                    {"operation": index, "name": effect.name, "code": "SOURCE_AUDIO_UNAVAILABLE"}
                )
                continue
            filters.append(f"[{audio_label}]asplit=2[ma{index}][waveaudio{index}]")
            audio_label = f"ma{index}"
            filters.append(
                f"[waveaudio{index}]showwaves=s={max(80, width // 2)}x{max(24, height // 30)}:mode=line:rate=30:colors=0xBAF56A,format=rgba[wave{index}]"
            )
            filters.append(
                f"[{current}][wave{index}]overlay=x=(W-w)/2:y=H*.58:shortest=1[mv{index}]"
            )
            current = f"mv{index}"
        if effect.name not in {"slow_replay", "speed_ramp", "freeze_text", "loop"}:
            applied.append(
                {
                    "operation": index,
                    "name": effect.name,
                    "provider": "fixed_local_filter",
                    "evidence": effect.evidence,
                }
            )
    overlays = _overlay_ass(directory, timeline.items, mapping, width, height)
    font_directory = CaptionRenderer().font_directory
    watermark = ""
    if commercial_watermark:
        watermark = (
            "drawtext=fontfile="
            + filter_path(font_directory / "Poppins-Regular.ttf")
            + f":text='ClipStudio':fontcolor=white@0.8:fontsize={max(12, round(width * 0.026))}:x=w-tw-w*.04:y=h-th-h*.04:box=1:boxcolor=black@0.3:boxborderw=8,"
        )
    filters.append(
        f"[{current}]"
        + watermark
        + f"ass=filename={filter_path(overlays)}:fontsdir={filter_path(font_directory)},format=yuv420p[v]"
    )
    if audio:
        filters.append(
            f"[{audio_label}]atrim=duration={mapping['output_duration_us'] / 1e6:.6f},alimiter=limit=0.95:level=0:latency=1[a]"
        )
    arguments.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
        ]
    )
    if audio:
        arguments.extend(["-map", "[a]", "-c:a", "aac", "-b:a", "128k", "-ar", "48000"])
    else:
        arguments.append("-an")
    arguments.extend(
        [
            "-t",
            f"{mapping['output_duration_us'] / 1e6:.6f}",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )
    runner._run(
        bounded_graph_command(runner, arguments, directory),
        code="MOMENT_RENDER_FAILED",
        phase="moment_editing",
    )
    metadata = MediaProbe(runner).inspect(destination, max_duration_seconds=121)
    if (
        (metadata["width"], metadata["height"]) != (width, height)
        or abs(metadata["duration_us"] - mapping["output_duration_us"]) > 70_000
        or metadata["has_audio"] != audio
    ):
        raise MediaError(
            "MOMENT_OUTPUT_INVALID", "O vídeo editado perdeu o alinhamento ou formato."
        )
    runner.decode(
        destination,
        video_stream_index=metadata["video_stream_index"],
        audio_stream_index=metadata["audio_stream_index"],
    )
    updated = {
        **result,
        "path": str(destination),
        "metadata": metadata,
        "duration_us": metadata["duration_us"],
        "output_duration_us": mapping["output_duration_us"],
        "moment_editing": {
            "version": "moment-render-v1",
            "applied": applied,
            "skipped": skipped,
            "time_map": mapping,
            "stickers_license": "owned_original_procedural",
            "interpolation": interpolation_report,
        },
        "warnings": sorted(set(result["warnings"] + timeline.warnings)),
    }
    if any(span["rate"] != 1 or span["replay"] for span in mapping["spans"]):
        _retime_captions(updated, mapping, directory)
    if commercial_watermark:
        updated["commercial_watermark"] = True
    return updated
