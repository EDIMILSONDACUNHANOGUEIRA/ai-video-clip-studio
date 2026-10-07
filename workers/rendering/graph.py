"""Local generated filter graphs with bounded Windows argv and FFmpeg compatibility."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from workers.rendering.media import FFmpegRunner, MediaError


def _file_option(runner: FFmpegRunner) -> str:
    cached = getattr(runner, "_clip_filter_file_option", None)
    if cached in {"-/filter_complex", "-filter_complex_script"}:
        return cached
    version = runner._run(
        [runner.ffmpeg_path, "-hide_banner", "-version"],
        code="clip_filter_compatibility",
        phase="filter_compatibility",
    )
    match = re.search(rb"(?m)^ffmpeg version (?:n)?([0-9]{1,2})(?:[.\s-])", version)
    if not match or int(match[1]) < 5:
        raise MediaError(
            "clip_filter_compatibility", "A versão de FFmpeg não permite este grafo local."
        )
    option = "-/filter_complex" if int(match[1]) >= 9 else "-filter_complex_script"
    runner._clip_filter_file_option = option
    return option


def bounded_graph_command(runner: FFmpegRunner, arguments: list[str], directory: Path) -> list[str]:
    """Use inline graphs normally; only large commands need a local graph file."""
    try:
        command_units = len(subprocess.list2cmdline(arguments).encode("utf-16-le")) // 2
    except UnicodeError:
        raise MediaError(
            "clip_filter_compatibility", "O comando local de render é inválido."
        ) from None
    if command_units <= 28_000:
        return arguments
    option = _file_option(runner)
    index = arguments.index("-filter_complex")
    graph, path = arguments[index + 1], directory / "render.filters"
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(graph)
    except OSError:
        raise MediaError(
            "clip_filter_write_failed", "Não foi possível preparar o render local."
        ) from None
    runner._remaining_timeout()
    return arguments[:index] + [option, str(path)] + arguments[index + 2 :]
