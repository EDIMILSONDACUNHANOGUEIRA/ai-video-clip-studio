"""Haar/motion trajectory planning; no client-supplied FFmpeg expressions."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, ProgressCallback, _source

MODEL_SHA256 = "0f7d4527844eb514d4a4948e822da90fbb16a34a0bbbbc6adc6498747a5aafb0"
MODEL_NAME = "haarcascade_frontalface_default.xml"
MAX_KEYFRAMES = 64


def _invalid() -> MediaError:
    return MediaError("reframe_invalid", "As opções de enquadramento são inválidas.")


def _number(value: object, lower: float = 0, upper: float = 1) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise _invalid()
    value = float(value)
    if not math.isfinite(value) or not lower <= value <= upper:
        raise _invalid()
    return value


def normalize_crop(crop: dict | None, duration_us: int) -> dict:
    if crop is None:
        crop = {"mode": "auto"}
    if not isinstance(crop, dict) or set(crop) - {
        "mode",
        "zoom",
        "x",
        "y",
        "keyframes",
        "coordinates",
    }:
        raise _invalid()
    mode = crop.get("mode", "auto")
    if not isinstance(mode, str) or mode not in {"auto", "center", "fit", "track"}:
        raise _invalid()
    zoom = _number(crop.get("zoom", 1), 1, 2)
    x, y = _number(crop.get("x", 0.5)), _number(crop.get("y", 0.5))
    if crop.get("coordinates", "normalized") != "normalized":
        raise _invalid()
    points = crop.get("keyframes", [])
    if not isinstance(points, list) or len(points) > MAX_KEYFRAMES:
        raise _invalid()
    if points and mode != "track":
        raise _invalid()
    keyframes, previous = [], -1
    for point in points:
        if not isinstance(point, dict) or set(point) - {"time_us", "x", "y", "scene_reset"}:
            raise _invalid()
        time_us = point.get("time_us")
        if (
            not isinstance(time_us, int)
            or isinstance(time_us, bool)
            or not previous < time_us <= duration_us
        ):
            raise _invalid()
        previous = time_us
        reset = point.get("scene_reset", False)
        if not isinstance(reset, bool):
            raise _invalid()
        keyframes.append(
            {
                "time_us": time_us,
                "x": _number(point.get("x")),
                "y": _number(point.get("y")),
                "scene_reset": reset,
            }
        )
    if mode == "track" and not keyframes:
        raise _invalid()
    if not keyframes:
        keyframes = [{"time_us": 0, "x": x, "y": y, "scene_reset": False}]
    if keyframes[0]["time_us"] > 0:
        keyframes.insert(0, {**keyframes[0], "time_us": 0})
    if len(keyframes) > MAX_KEYFRAMES:
        raise _invalid()
    return {"mode": mode, "zoom": zoom, "keyframes": keyframes, "coordinates": "normalized"}


def _expression(points: list[dict], axis: str) -> str:
    """Every keyframe participates, with a discontinuity at scene boundaries."""
    expression = f"{points[-1][axis]:.8f}"
    for previous, following in reversed(list(zip(points, points[1:], strict=False))):
        a, b = previous["time_us"] / 1e6, following["time_us"] / 1e6
        if following["scene_reset"]:
            value = f"{previous[axis]:.8f}"
        else:
            value = (
                f"({previous[axis]:.8f}+({following[axis] - previous[axis]:.8f})"
                f"*max(0,min(1,(t-{a:.6f})/{b - a:.6f})))"
            )
        expression = f"if(lt(t,{b:.6f}),{value},{expression})"
    return expression


def crop_filter(plan: dict) -> str:
    """Private bounded numbers become a filter; caller text cannot enter it."""
    if plan["mode"] == "fit":
        return "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
    zoom = plan["zoom"]
    points = plan["keyframes"]
    x, y = _expression(points, "x"), _expression(points, "y")
    return (
        f"crop=w='max(2,trunc(min(iw,ih*9/16)/{zoom:.8f}/2)*2)'"
        f":h='max(2,trunc(min(ih,iw*16/9)/{zoom:.8f}/2)*2)'"
        f":x='max(0,min(iw-ow,iw*({x})-ow/2))'"
        f":y='max(0,min(ih-oh,ih*({y})-oh/2))',scale=1080:1920,setsar=1"
    )


class ReframePlanner:
    def __init__(self, runner: FFmpegRunner, *, max_frames: int = 48):
        if (
            not isinstance(max_frames, int)
            or isinstance(max_frames, bool)
            or not 2 <= max_frames <= 64
        ):
            raise ValueError("max_frames must be an integer between 2 and 64")
        self.runner, self.max_frames = runner, max_frames

    @staticmethod
    def _detector():
        try:
            import cv2
            import numpy as np
        except ImportError:
            return None, None, None, "OPENCV_UNAVAILABLE_CENTER_FALLBACK"
        model = Path(cv2.data.haarcascades) / MODEL_NAME
        try:
            contents = model.read_bytes()
        except OSError:
            return cv2, np, None, "FACE_MODEL_UNAVAILABLE_MOTION_FALLBACK"
        if (
            hashlib.sha256(contents).hexdigest() != MODEL_SHA256
            or b"Intel License Agreement" not in contents[:5000]
        ):
            return cv2, np, None, "FACE_MODEL_UNVERIFIED_MOTION_FALLBACK"
        detector = cv2.CascadeClassifier(str(model))
        if detector.empty():
            return cv2, np, None, "FACE_MODEL_INVALID_MOTION_FALLBACK"
        return cv2, np, detector, None

    def plan(
        self,
        source: Path,
        metadata: dict,
        *,
        start_us: int,
        end_us: int,
        crop: dict | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        source = _source(source)
        if (
            not isinstance(start_us, int)
            or isinstance(start_us, bool)
            or not isinstance(end_us, int)
            or isinstance(end_us, bool)
            or start_us < 0
            or not 0 < end_us - start_us <= 300_000_000
        ):
            raise _invalid()
        duration = end_us - start_us
        options = normalize_crop(crop, duration)
        if options["mode"] != "auto":
            return {
                **options,
                "method": "manual" if options["mode"] == "track" else options["mode"],
                "analyzed_frames": 0,
                "face_frames": 0,
                "motion_frames": 0,
                "scene_resets": 0,
                "model_sha256": None,
                "warnings": [],
            }
        cv2, np, detector, warning = self._detector()
        warnings = [warning] if warning else []
        if cv2 is None or np is None:
            return {
                **options,
                "mode": "center",
                "method": "center",
                "analyzed_frames": 0,
                "face_frames": 0,
                "motion_frames": 0,
                "scene_resets": 0,
                "model_sha256": None,
                "warnings": warnings,
            }
        width, height = metadata["width"], metadata["height"]
        sar = str(metadata.get("sample_aspect_ratio") or "1:1").split(":")
        width *= float(sar[0]) / float(sar[1]) if len(sar) == 2 and sar[0] != "0" else 1
        if abs(metadata.get("rotation_degrees", 0)) % 180 == 90:
            width, height = height, width
        ratio = min(320 / width, 320 / height)
        target_width, target_height = max(24, round(width * ratio)), max(24, round(height * ratio))
        count = min(self.max_frames, max(2, math.ceil(duration / 500_000) + 1))
        last_time = max(0, duration - 100_000)
        sample_times = sorted({round(i * last_time / (count - 1)) for i in range(count)})
        points, previous_frame, previous_xy = (
            [],
            None,
            (options["keyframes"][0]["x"], options["keyframes"][0]["y"]),
        )
        face_frames = motion_frames = resets = 0
        for index, relative_us in enumerate(sample_times):
            self.runner._remaining_timeout()
            absolute_us = start_us + relative_us + metadata["canonical_origin_us"]
            seek_us = max(0, absolute_us - (metadata["format_start_us"] or 0))
            arguments = [
                self.runner.ffmpeg_path,
                "-hide_banner",
                "-v",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "file,pipe",
                "-seek_timestamp",
                "0",
                "-ss",
                f"{seek_us / 1e6:.6f}",
                "-i",
                str(source),
                "-map",
                f"0:{metadata['video_stream_index']}",
                "-an",
                "-vf",
                f"scale={target_width}:{target_height},format=gray",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
            output = self.runner._run(arguments, code="reframe_decode_failed", phase="reframe")
            if len(output) != target_width * target_height:
                warnings.append("REFRAME_SAMPLE_MISSING_CENTER_FALLBACK")
                continue
            frame = np.frombuffer(output, dtype=np.uint8).reshape((target_height, target_width))
            scene_reset = (
                previous_frame is not None
                and float(np.mean(cv2.absdiff(frame, previous_frame))) > 48
            )
            if scene_reset:
                resets += 1
                previous_xy = (0.5, 0.5)
            faces = (
                detector.detectMultiScale(frame, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24))
                if detector is not None
                else []
            )
            xy = None
            if len(faces):
                # Prefer a persistent nearby large face, rather than arbitrary order.
                face = max(
                    faces,
                    key=lambda f: (
                        float(f[2] * f[3])
                        / (1 + 4 * ((f[0] + f[2] / 2) / target_width - previous_xy[0]) ** 2)
                    ),
                )
                xy = (
                    (float(face[0]) + float(face[2]) / 2) / target_width,
                    (float(face[1]) + float(face[3]) / 2) / target_height,
                )
                face_frames += 1
            elif previous_frame is not None and not scene_reset:
                # Motion focus uses the current foreground among pixels that changed;
                # this avoids averaging a moving object's old and new positions.
                difference = cv2.absdiff(frame, previous_frame)
                weight = np.where(difference > 18, frame.astype(np.float64), 0)
                total = float(weight.sum())
                if total > target_width * target_height * 0.5:
                    ys, xs = np.indices(frame.shape)
                    xy = (
                        float((weight * xs).sum()) / total / target_width,
                        float((weight * ys).sum()) / total / target_height,
                    )
                    motion_frames += 1
            if xy is None:
                # Short gaps hold framing before returning gently to center.
                xy = previous_xy if points and index < 3 else (0.5, 0.5)
            elapsed = (relative_us - points[-1]["time_us"]) / 1e6 if points else 0
            if points and not scene_reset:
                smooth = tuple(previous_xy[a] + 0.65 * (xy[a] - previous_xy[a]) for a in (0, 1))
                maximum = max(0.05, min(0.4, elapsed * 0.7))
                xy = tuple(
                    previous_xy[a] + max(-maximum, min(maximum, smooth[a] - previous_xy[a]))
                    for a in (0, 1)
                )
            xy = (max(0, min(1, xy[0])), max(0, min(1, xy[1])))
            points.append(
                {
                    "time_us": relative_us,
                    "x": round(xy[0], 6),
                    "y": round(xy[1], 6),
                    "scene_reset": bool(scene_reset),
                }
            )
            previous_xy, previous_frame = xy, frame
            self.runner._remaining_timeout()
            if progress:
                try:
                    progress(
                        {
                            "phase": "reframe",
                            "analyzed_frames": index + 1,
                            "frames_total": len(sample_times),
                        }
                    )
                except MediaAbort:
                    raise
                except Exception:
                    pass
        analyzed_frames = len(points)
        if not points:
            points = options["keyframes"]
        if not face_frames:
            warnings.append("NO_FACE_DETECTED_MOTION_OR_CENTER_USED")
        # The first valid motion result can initialize a static scene's framing.
        # Scene resets remain explicit and do not interpolate through a cut.
        if len(points) > 1 and not points[1]["scene_reset"] and not face_frames and motion_frames:
            points[0] = {**points[0], "x": points[1]["x"], "y": points[1]["y"]}
        return {
            **options,
            "mode": "track",
            "keyframes": points,
            "method": "haar_motion_center",
            "analyzed_frames": analyzed_frames,
            "face_frames": face_frames,
            "motion_frames": motion_frames,
            "scene_resets": resets,
            "model_sha256": MODEL_SHA256 if detector is not None else None,
            "warnings": sorted(set(warnings)),
        }
