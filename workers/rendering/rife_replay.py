"""Use the existing pinned RIFE midpoint provider only within its verified 640px contract."""

from copy import copy
from pathlib import Path
from uuid import uuid4


def prepare_rife_replay(source, span, directory, runner, settings):
    from workers.advanced.interpolation import RifeInterpolation
    from workers.rendering.media import MediaProbe

    report = {
        "requested": True,
        "applied": False,
        "provider": "rife_ncnn_cpu",
        "code": "EXISTING_RIFE_UNAVAILABLE",
    }
    if settings is None:
        return None, report
    provider = RifeInterpolation.from_settings(settings)
    readiness = provider.readiness()
    if readiness != "ready":
        return None, {**report, "code": "EXISTING_RIFE_" + readiness.upper()}
    metadata = MediaProbe(runner).inspect(source)
    # Do not downscale a professional export to fit an optional model's contract.
    if max(metadata["width"], metadata["height"]) > 640:
        return None, {**report, "code": "RIFE_FRAME_CONTRACT_640PX_ORIGINAL_FRAMES_PRESERVED"}
    a, b = span["base_start_us"], span["base_end_us"]
    if b - a > 1_000_000:
        return None, {**report, "code": "RIFE_REPLAY_LIMIT_ONE_SECOND"}
    attempt = Path(directory) / ("rife-replay-" + uuid4().hex)
    attempt.mkdir(mode=0o700)
    runner._run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            f"{a / 1e6:.6f}",
            "-i",
            str(source),
            "-t",
            f"{(b - a) / 1e6:.6f}",
            "-an",
            "-vf",
            "fps=30,format=rgb24",
            "-frames:v",
            "30",
            "-map_metadata",
            "-1",
            str(attempt / "input-%03d.png"),
        ],
        code="RIFE_REPLAY_FRAMES_FAILED",
        phase="moment_editing",
    )
    inputs = sorted(attempt.glob("input-*.png"))
    if not 2 <= len(inputs) <= 30:
        return None, {**report, "code": "RIFE_REPLAY_FRAMES_UNAVAILABLE"}
    interpolated, cuts = 0, 0
    from PIL import Image, ImageChops, ImageStat

    for index, first in enumerate(inputs):
        runner._remaining_timeout()
        with (attempt / f"output-{index * 2:03d}.png").open("xb") as stream:
            stream.write(first.read_bytes())
        second = inputs[min(index + 1, len(inputs) - 1)]
        midpoint = attempt / f"output-{index * 2 + 1:03d}.png"
        with Image.open(first) as picture_a, Image.open(second) as picture_b:
            difference = sum(ImageStat.Stat(ImageChops.difference(picture_a, picture_b)).mean) / (
                3 * 255
            )
        if index == len(inputs) - 1 or difference > 0.3:
            cuts += int(difference > 0.3)
            with midpoint.open("xb") as stream:
                stream.write(first.read_bytes())
        else:
            bounded_settings = copy(settings)
            bounded_settings.advanced_video_timeout_seconds = min(
                settings.advanced_video_timeout_seconds, max(1, int(runner._remaining_timeout()))
            )
            provider.settings = bounded_settings
            output, _ = provider.midpoint(
                first, second, midpoint, work_directory=attempt, check=runner._remaining_timeout
            )
            if output is None:
                return None, {
                    **report,
                    "code": "RIFE_MIDPOINT_UNAVAILABLE_ORIGINAL_FRAMES_PRESERVED",
                }
            interpolated += 1
    if not interpolated:
        return None, {
            **report,
            "code": "RIFE_NO_CONTINUOUS_SCENE_PAIRS_ORIGINAL_FRAMES_PRESERVED",
            "scene_pairs_preserved": cuts,
        }
    return attempt / "output-%03d.png", {
        **report,
        "applied": True,
        "code": "EXISTING_VERIFIED_RIFE_APPLIED",
        "interpolated_midpoints": interpolated,
        "scene_pairs_preserved": cuts,
        "frame_count": len(inputs) * 2,
        "model": "rife-v4.6",
    }
