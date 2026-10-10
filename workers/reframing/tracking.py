"""Face-following trajectory planning; no client-supplied FFmpeg expressions."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, ProgressCallback, _source

MODEL_SHA256 = "0f7d4527844eb514d4a4948e822da90fbb16a34a0bbbbc6adc6498747a5aafb0"
MODEL_NAME = "haarcascade_frontalface_default.xml"
MAX_KEYFRAMES = 64
DETECT_SIDE = 480  # Longest side of the grayscale frame given to the face detector.
HOLD_US = 2_500_000  # Keep framing on the last face this long when detection drops out.
RETURN_SPEED = 0.05  # Normalized units per second drifting back to center after the hold.
DEAD_ZONE = (0.03, 0.04)  # Face movement below this is noise, not a reason to move the crop.


def follow_step(
    previous_xy: tuple[float, float],
    face_xy: tuple[float, float] | None,
    *,
    elapsed_s: float,
    since_face_us: int | None,
    scene_reset: bool,
) -> tuple[float, float]:
    """Next crop center. Only a face moves the crop toward a new place.

    Loose motion (a waving hand, a passing object) never steers the crop. When the
    face is lost the crop holds, then eases back to center instead of jumping.
    """
    if scene_reset:
        return face_xy if face_xy is not None else (0.5, 0.5)
    if face_xy is None:
        if since_face_us is not None and since_face_us <= HOLD_US:
            return previous_xy
        step = RETURN_SPEED * max(0.0, elapsed_s)
        return tuple(previous_xy[a] + max(-step, min(step, 0.5 - previous_xy[a])) for a in (0, 1))
    if all(abs(face_xy[a] - previous_xy[a]) <= DEAD_ZONE[a] for a in (0, 1)):
        return previous_xy
    smooth = tuple(previous_xy[a] + 0.65 * (face_xy[a] - previous_xy[a]) for a in (0, 1))
    maximum = max(0.05, min(0.4, elapsed_s * 0.7))
    xy = tuple(
        previous_xy[a] + max(-maximum, min(maximum, smooth[a] - previous_xy[a])) for a in (0, 1)
    )
    return (max(0.0, min(1.0, xy[0])), max(0.0, min(1.0, xy[1])))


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
    if not isinstance(mode, str) or mode not in {
        "auto",
        "center",
        "fit",
        "fit_blur",
        "split",
        "track",
    }:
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


def crop_filter(plan: dict, canvas=(1080, 1920)) -> str:
    """Private bounded numbers become a filter; caller text cannot enter it."""
    from backend.schemas.output import validate_canvas

    width, height = validate_canvas(canvas)
    if plan["mode"] in {"webcam_split", "people_stacked"}:
        from backend.schemas.moments import MomentLayout

        layout = MomentLayout.model_validate(
            {key: plan[key] for key in ("mode", "regions", "confidence")}
            | {"provider": plan["method"]}
        )
        half = height // 4 * 2
        top = layout.regions[0]

        def region_filter(region, target_height):
            return (
                f"crop=w='max(2,trunc(iw*{region.width:.6f}/2)*2)':h='max(2,trunc(ih*{region.height:.6f}/2)*2)'"
                + f":x='trunc(iw*{region.x:.6f}/2)*2':y='trunc(ih*{region.y:.6f}/2)*2',"
                + f"scale={width}:{target_height}:force_original_aspect_ratio=decrease,pad={width}:{target_height}:(ow-iw)/2:(oh-ih)/2:color=black"
            )

        bottom = (
            region_filter(layout.regions[1], height - half)
            if layout.mode == "people_stacked"
            else f"scale={width}:{height - half}:force_original_aspect_ratio=decrease,pad={width}:{height - half}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
        return (
            "split=2[layout_face][layout_screen];"
            + f"[layout_face]{region_filter(top, half)}[layout_top];"
            + f"[layout_screen]{bottom}[layout_bottom];[layout_top][layout_bottom]vstack=inputs=2,setsar=1"
        )
    if plan["mode"] == "fit_blur":
        return (
            "split=2[layout_bg][layout_fg];"
            f"[layout_bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=24[layout_blur];"
            f"[layout_fg]scale={width}:{height}:force_original_aspect_ratio=decrease[layout_sharp];"
            "[layout_blur][layout_sharp]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    if plan["mode"] == "split":
        half = height // 4 * 2
        face = _crop_expression({**plan, "mode": "track"}, width, half)
        return (
            "split=2[layout_face][layout_screen];"
            f"[layout_face]{face}[layout_top];"
            f"[layout_screen]scale={width}:{height - half}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height - half}:(ow-iw)/2:(oh-ih)/2:color=black[layout_bottom];"
            "[layout_top][layout_bottom]vstack=inputs=2,setsar=1"
        )
    if plan["mode"] == "fit":
        return f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
    return _crop_expression(plan, width, height)


def _crop_expression(plan, width, height):
    zoom = plan["zoom"]
    points = plan["keyframes"]
    x, y = _expression(points, "x"), _expression(points, "y")
    a, b = (9, 16) if (width, height) == (1080, 1920) else (width, height)
    return (
        f"crop=w='max(2,trunc(min(iw,ih*{a}/{b})/{zoom:.8f}/2)*2)'"
        f":h='max(2,trunc(min(ih,iw*{b}/{a})/{zoom:.8f}/2)*2)'"
        f":x='max(0,min(iw-ow,iw*({x})-ow/2))'"
        f":y='max(0,min(ih-oh,ih*({y})-oh/2))',scale={width}:{height},setsar=1"
    )


class ReframePlanner:
    def __init__(self, runner: FFmpegRunner, *, max_frames: int = 64, landmark_service=None):
        if (
            not isinstance(max_frames, int)
            or isinstance(max_frames, bool)
            or not 2 <= max_frames <= 64
        ):
            raise ValueError("max_frames must be an integer between 2 and 64")
        self.runner, self.max_frames = runner, max_frames
        self.landmark_service = landmark_service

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
            return cv2, np, None, "FACE_MODEL_UNAVAILABLE_CENTER_FALLBACK"
        if (
            hashlib.sha256(contents).hexdigest() != MODEL_SHA256
            or b"Intel License Agreement" not in contents[:5000]
        ):
            return cv2, np, None, "FACE_MODEL_UNVERIFIED_CENTER_FALLBACK"
        detector = cv2.CascadeClassifier(str(model))
        if detector.empty():
            return cv2, np, None, "FACE_MODEL_INVALID_CENTER_FALLBACK"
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
        split_layout = options["mode"] == "split"
        if options["mode"] not in {"auto", "split"}:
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
                "mode": "split" if split_layout else "center",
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
        ratio = min(DETECT_SIDE / width, DETECT_SIDE / height)
        target_width, target_height = max(24, round(width * ratio)), max(24, round(height * ratio))
        count = min(self.max_frames, max(2, math.ceil(duration / 400_000) + 1))
        last_time = max(0, duration - 100_000)
        sample_times = sorted({round(i * last_time / (count - 1)) for i in range(count)})
        service = self.landmark_service
        modern_enabled = bool(
            service and service.enabled and service.offline_verified and service.face_model_path
        )
        samples = []
        points, previous_frame, previous_xy = (
            [],
            None,
            (options["keyframes"][0]["x"], options["keyframes"][0]["y"]),
        )
        face_frames = motion_frames = resets = 0
        last_face_us = first_face_index = None
        for relative_us in sample_times:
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
                f"scale={target_width}:{target_height},format={'rgb24' if modern_enabled else 'gray'}",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
            output = self.runner._run(arguments, code="reframe_decode_failed", phase="reframe")
            if len(output) != target_width * target_height * (3 if modern_enabled else 1):
                warnings.append("REFRAME_SAMPLE_MISSING_CENTER_FALLBACK")
                continue
            raw = np.frombuffer(output, dtype=np.uint8)
            rgb = raw.reshape((target_height, target_width, 3)) if modern_enabled else None
            frame = (
                cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                if modern_enabled
                else raw.reshape((target_height, target_width))
            )
            faces = (
                detector.detectMultiScale(
                    cv2.equalizeHist(frame), scaleFactor=1.1, minNeighbors=4, minSize=(24, 24)
                )
                if detector is not None
                else []
            )
            boxes = [
                (
                    float(x) / target_width,
                    float(y) / target_height,
                    float(x + w) / target_width,
                    float(y + h) / target_height,
                    0.65,
                )
                for x, y, w, h in faces
            ]
            sample = {"time_us": relative_us, "frame": frame, "faces": boxes}
            if modern_enabled:
                encoded, jpeg = cv2.imencode(
                    ".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80]
                )
                if not encoded:
                    raise MediaError(
                        "reframe_decode_failed", "Não foi possível analisar o enquadramento."
                    )
                sample["jpeg"] = jpeg.tobytes()
            samples.append(sample)
        from workers.reframing.face_association import (
            FaceAssociation,
            detect_modern_batches,
            stable_initial_face,
        )

        modern = detect_modern_batches(
            service if modern_enabled else None, samples, check=self.runner._remaining_timeout
        )
        initial = []
        for sample in samples[:3]:
            if initial and (
                sample["time_us"] - samples[0]["time_us"] > 1_000_000
                or float(np.mean(cv2.absdiff(sample["frame"], samples[0]["frame"]))) > 48
            ):
                break
            initial.append(modern.get(sample["time_us"], sample["faces"]))
        association = FaceAssociation(stable_initial_face(initial))
        modern_count = 0
        if modern_enabled and not modern:
            warnings.append("MEDIAPIPE_UNAVAILABLE_HAAR_FALLBACK")
        for index, sample in enumerate(samples):
            relative_us, frame = sample["time_us"], sample["frame"]
            self.runner._remaining_timeout()
            scene_reset = (
                previous_frame is not None
                and float(np.mean(cv2.absdiff(frame, previous_frame))) > 48
            )
            if scene_reset:
                resets += 1
                previous_xy = (0.5, 0.5)
            faces = modern.get(relative_us, sample["faces"])
            modern_count += int(relative_us in modern)
            face = association.choose(faces, relative_us, previous_xy, scene_reset=scene_reset)
            xy = None
            if face is not None:
                xy = (
                    (face[0] + face[2]) / 2,
                    (face[1] + face[3]) / 2,
                )
                face_frames += 1
                last_face_us = relative_us
                if first_face_index is None:
                    first_face_index = len(points)
            # Motion is deliberately ignored: a moving hand must not steer the crop.
            elapsed = (relative_us - points[-1]["time_us"]) / 1e6 if points else 0
            if not points:
                # Nothing to smooth against yet: start directly on the first face seen.
                xy = xy if xy is not None else previous_xy
            else:
                xy = follow_step(
                    previous_xy,
                    xy,
                    elapsed_s=elapsed,
                    since_face_us=None if last_face_us is None else relative_us - last_face_us,
                    scene_reset=scene_reset,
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
            warnings.append("NO_FACE_DETECTED_CENTER_USED")
        elif first_face_index:
            # Frames before the first face start already on it, so the crop does not
            # glide in from the center. Back-fill stops at the first scene cut.
            first = points[first_face_index]
            scene_start = max(
                (i for i in range(first_face_index + 1) if points[i]["scene_reset"]), default=0
            )
            for i in range(scene_start, first_face_index):
                points[i] = {**points[i], "x": first["x"], "y": first["y"]}
        return {
            **options,
            "mode": "split" if split_layout else "track",
            "keyframes": points,
            "method": "mediapipe_bytetrack_face_hold"
            if modern_count
            else "haar_bytetrack_face_hold"
            if face_frames and association.available
            else "haar_face_hold",
            **(
                {
                    "modern_frames": modern_count,
                    "association": "bytetrack"
                    if association.available
                    else "area_distance_fallback",
                }
                if face_frames or modern_count
                else {}
            ),
            "analyzed_frames": analyzed_frames,
            "face_frames": face_frames,
            "motion_frames": motion_frames,
            "scene_resets": resets,
            "model_sha256": service.face_model_sha256
            if modern_count
            else MODEL_SHA256
            if detector is not None
            else None,
            "warnings": sorted(set(warnings)),
        }
