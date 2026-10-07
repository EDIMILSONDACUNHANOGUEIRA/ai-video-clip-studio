"""Local synthetic benchmark. Never uploads footage or downloads optional engines."""

import argparse
import importlib.metadata
import json
import os
import platform
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from backend.schemas.editing import EditingContext, EditingOptions
from workers.ai_editor import DirectorAgent, ReviewerAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.visual_context import VisualContextBuilder
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner


def version(package):
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def run(directory):
    directory.mkdir(parents=True, exist_ok=False)
    runner = FFmpegRunner(
        os.environ.get("STUDIO_FFMPEG_PATH", "ffmpeg"),
        os.environ.get("STUDIO_FFPROBE_PATH", "ffprobe"),
        60,
    )
    source = directory / "synthetic.mp4"
    command = [
        runner.ffmpeg_path,
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=640x360:rate=30:duration=5",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=5",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(source),
    ]
    result = subprocess.run(command, timeout=30, capture_output=True, shell=False)
    if result.returncode:
        raise RuntimeError("Synthetic fixture generation failed")
    context = EditingContext(
        video_id=uuid4(), source_duration_us=5_000_000, start_us=0, end_us=5_000_000
    )
    compiled = compile_edit(DirectorAgent().direct(context).plan, context, EditingOptions())
    measured = []
    for index in range(3):
        start = time.perf_counter()
        output = ClipRenderer(runner).render_clip(
            source,
            directory / f"render-{index}.mp4",
            start_us=0,
            end_us=5_000_000,
            crop={"mode": "fit"},
            effects=compiled.effects,
        )
        elapsed = time.perf_counter() - start
        technical = ReviewerAgent().review_render(compiled, output, expected_audio=True)
        review_start = time.perf_counter()
        samples = VisualContextBuilder().build(
            Path(output["path"]), output["metadata"], context, runner=runner
        )
        measured.append(
            {
                "render_seconds": round(elapsed, 4),
                "sparse_review_seconds": round(time.perf_counter() - review_start, 4),
                "frames": len(samples.context.frames),
                "bytes": Path(output["path"]).stat().st_size,
                "duration_error_us": abs(output["metadata"]["duration_us"] - 5_000_000),
                "technical_status": technical.status,
            }
        )
    evidence = {
        "version": "editor-engine-benchmark-v1",
        "fixture": "locally generated testsrc2 and sine, five seconds",
        "platform": platform.system(),
        "python": platform.python_version(),
        "baseline": {
            "renderer": "FFmpeg",
            "asr_package_version": version("faster-whisper"),
            "tracker": "existing Haar/motion",
            "runs": measured,
        },
        "candidates": {
            "remotion": {
                "status": "not_benchmarked",
                "reason": "No installed integration or comparative license-approved workload.",
            },
            "whisperx": {
                "installed_version": version("whisperx"),
                "status": "not_benchmarked",
                "reason": "Requires separate authorized alignment/diarization models and reference transcript.",
            },
            "sam2": {
                "installed_version": version("sam2"),
                "status": "not_benchmarked",
                "reason": "Requires an authorized checkpoint and object-mask reference dataset.",
            },
        },
        "decision": "Keep current engines. Optional integrations remain disabled until comparative quality, latency, memory and licensing checks pass.",
    }
    (directory / "result.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=True))
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.output)
