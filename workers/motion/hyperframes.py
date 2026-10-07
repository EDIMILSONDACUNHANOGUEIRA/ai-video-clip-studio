"""Runs the pinned HyperFrames CLI on a fixed template and returns a verified overlay file.

The command line is fixed (no shell); the only inputs are the validated request, written as a
HyperFrames variables file, and numeric durations substituted into the template. HyperFrames
writes an RGBA PNG sequence that FFmpeg packs into a lossless MOV (PNG codec) with alpha.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from pathlib import Path
from uuid import uuid4

from workers.motion.schema import HEIGHT, WIDTH, MotionRequest

TEMPLATE_ROOT = Path(__file__).resolve().parent / "templates"
FONT_ROOT = Path(__file__).resolve().parents[1] / "captions" / "fonts"
FONTS = ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")
MAX_OVERLAY_BYTES = 128 * 1024 * 1024
OUTPUT_LOG_LIMIT = 4000


class MotionError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _environment(settings, workspace: Path) -> dict:
    home = workspace / "home"
    temporary = workspace / "tmp"
    home.mkdir()
    temporary.mkdir()
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(temporary),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".state"),
        "LANG": "C.UTF-8",
        "CONTAINER": "true",
        # No telemetry, update checks, skill downloads or browser downloads.
        "DO_NOT_TRACK": "1",
        "HYPERFRAMES_NO_TELEMETRY": "1",
        "HYPERFRAMES_NO_UPDATE_CHECK": "1",
        "HYPERFRAMES_NO_AUTO_INSTALL": "1",
        "HYPERFRAMES_SKIP_SKILLS": "1",
        "PUPPETEER_SKIP_DOWNLOAD": "true",
        "HYPERFRAMES_BROWSER_PATH": str(settings.motion_browser_path),
        "PRODUCER_HEADLESS_SHELL_PATH": str(settings.motion_browser_path),
        "HYPERFRAMES_FFMPEG_PATH": str(settings.motion_ffmpeg_path),
        "HYPERFRAMES_FFPROBE_PATH": str(settings.motion_ffprobe_path),
        "PRODUCER_LOW_MEMORY_MODE": "true",
        "PRODUCER_BROWSER_GPU_MODE": "software",
        "PRODUCER_EXPERIMENTAL_FAST_CAPTURE": "false",
    }


def _run(arguments, *, timeout, env, cwd, code):
    process = subprocess.Popen(
        arguments, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, shell=False, start_new_session=True,
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise MotionError("MOTION_TIMEOUT") from None
    if process.returncode != 0:
        raise MotionError(code)
    return output.decode("utf-8", errors="replace")[-OUTPUT_LOG_LIMIT:]


class HyperFramesRenderer:
    def __init__(self, settings):
        self.settings = settings

    def ready(self) -> bool:
        paths = (self.settings.motion_node_path, self.settings.hyperframes_cli,
                 self.settings.motion_browser_path, self.settings.motion_ffmpeg_path)
        return all(Path(path).is_file() for path in paths) and all(
            (TEMPLATE_ROOT / name / "index.html").is_file() for name in ("lower-third-v1",)
        )

    def version(self) -> str:
        package = Path(self.settings.hyperframes_cli).resolve().parents[1] / "package.json"
        return str(json.loads(package.read_text(encoding="utf-8"))["version"])

    def _project(self, request: MotionRequest, workspace: Path) -> tuple[Path, Path]:
        project = workspace / "project"
        (project / "fonts").mkdir(parents=True)
        seconds = request.duration_us / 1_000_000
        html = (TEMPLATE_ROOT / request.template / "index.html").read_text(encoding="utf-8")
        html = html.replace("__DURATION_S__", f"{seconds:.3f}").replace(
            "__EXIT_DELAY_S__", f"{max(0.0, seconds - 0.35):.3f}"
        )
        if "__" in html.replace("window.__hyperframes", ""):
            raise MotionError("MOTION_TEMPLATE_INVALID")
        (project / "index.html").write_text(html, encoding="utf-8")
        for font in FONTS:
            shutil.copyfile(FONT_ROOT / font, project / "fonts" / font)
        variables = workspace / "variables.json"
        variables.write_text(json.dumps(request.variables.model_dump(mode="json")), encoding="utf-8")
        return project, variables

    def render(self, request: MotionRequest, workspace: Path) -> Path:
        workspace = Path(workspace)
        env = _environment(self.settings, workspace)
        project, variables = self._project(request, workspace)
        frames = workspace / "frames"
        _run(
            [
                str(self.settings.motion_node_path), str(self.settings.hyperframes_cli), "render",
                str(project), "--output", str(frames), "--format", "png-sequence",
                "--fps", str(request.fps), "--workers", "1", "--low-memory-mode",
                "--no-browser-gpu", "--strict", "--quiet",
                "--variables-file", str(variables), "--strict-variables",
            ],
            timeout=self.settings.motion_render_timeout_seconds, env=env, cwd=workspace,
            code="MOTION_RENDER_FAILED",
        )
        pngs = sorted(path for path in frames.rglob("*.png") if path.is_file())
        if abs(len(pngs) - request.frame_count) > 1:
            raise MotionError("MOTION_FRAMES_INVALID")
        sequence = workspace / "sequence"
        sequence.mkdir()
        for index, path in enumerate(pngs):
            path.rename(sequence / f"{index:05d}.png")
        overlay = workspace / "overlay.mov"
        _run(
            [
                str(self.settings.motion_ffmpeg_path), "-hide_banner", "-v", "error", "-nostdin", "-n",
                "-framerate", str(request.fps), "-start_number", "0", "-i", str(sequence / "%05d.png"),
                "-c:v", "png", "-pix_fmt", "rgba", "-map_metadata", "-1", "-f", "mov", str(overlay),
            ],
            timeout=self.settings.motion_render_timeout_seconds, env=env, cwd=workspace,
            code="MOTION_ENCODE_FAILED",
        )
        self.verify(overlay, request, env=env, cwd=workspace)
        return overlay

    def verify(self, overlay: Path, request: MotionRequest, *, env, cwd) -> None:
        """Reject an overlay that is not the expected transparent 1080x1920 graphic."""
        if not overlay.is_file() or not 0 < overlay.stat().st_size <= MAX_OVERLAY_BYTES:
            raise MotionError("MOTION_OUTPUT_INVALID")
        probe = json.loads(_run(
            [str(self.settings.motion_ffprobe_path), "-v", "error", "-select_streams", "v:0",
             "-count_frames", "-show_entries",
             "stream=codec_name,pix_fmt,width,height,avg_frame_rate,nb_read_frames",
             "-of", "json", str(overlay)],
            timeout=60, env=env, cwd=cwd, code="MOTION_OUTPUT_INVALID",
        ))
        stream = (probe.get("streams") or [{}])[0]
        frames = int(stream.get("nb_read_frames") or 0)
        if (
            stream.get("codec_name") != "png" or stream.get("pix_fmt") != "rgba"
            or (stream.get("width"), stream.get("height")) != (WIDTH, HEIGHT)
            or stream.get("avg_frame_rate") != f"{request.fps}/1"
            or abs(frames - request.frame_count) > 1
        ):
            raise MotionError("MOTION_OUTPUT_INVALID")
        # The first frame is empty (the card animates in) and the middle frame shows the card:
        # a bounded covered area and transparent corners, never an opaque full frame.
        first = self._frame(overlay, 0, env=env, cwd=cwd)[3::4]
        middle = self._frame(overlay, frames // 2, env=env, cwd=cwd)[3::4]
        covered = len(middle) - middle.count(0)
        if (
            first.count(0) != len(first) or middle[0] != 0 or middle[-1] != 0
            or not WIDTH * HEIGHT * 0.004 < covered < WIDTH * HEIGHT * 0.5
        ):
            raise MotionError("MOTION_OUTPUT_INVALID")

    def _frame(self, overlay: Path, index: int, *, env, cwd) -> bytes:
        target = Path(cwd) / f"frame-{index}-{uuid4().hex}.rgba"
        _run(
            [str(self.settings.motion_ffmpeg_path), "-hide_banner", "-v", "error", "-nostdin", "-n",
             "-i", str(overlay), "-vf", f"select=eq(n\\,{index})", "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "rgba", str(target)],
            timeout=60, env=env, cwd=cwd, code="MOTION_OUTPUT_INVALID",
        )
        data = target.read_bytes()
        target.unlink()
        if len(data) != WIDTH * HEIGHT * 4:
            raise MotionError("MOTION_OUTPUT_INVALID")
        return data
