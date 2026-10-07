"""Optional local subject analysis, isolated from the Celery worker's process.

The caller verifies network isolation. This module never downloads a model and
does not claim that environment variables disable MediaPipe telemetry.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from backend.schemas.landmarks import LandmarkBatch, LandmarkRegion, LandmarkSample
from backend.schemas.understanding import FaceBox
from workers.model_manager.usage import mark

MAX_FRAMES = 8
MAX_JPEG_BYTES = 180_000
MAX_INPUT_BYTES = 2 * 1024**2
MAX_OUTPUT_BYTES = 64 * 1024
MAX_MODEL_BYTES = 32 * 1024**2
MAX_RSS_BYTES = 1024**3
_DIGEST = re.compile(r"^[a-f0-9]{64}$")


def _finite(value):
    if isinstance(value, (bool, str, bytes)):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _region(kind, left, top, right, bottom, confidence=None):
    values = [_finite(value) for value in (left, top, right, bottom)]
    if any(value is None for value in values):
        return None
    left, top, right, bottom = [max(0.0, min(1.0, value)) for value in values]
    if right <= left or bottom <= top:
        return None
    if confidence is not None and (
        _finite(confidence) is None or not 0 <= float(confidence) <= 1
    ):
        return None
    return LandmarkRegion(
        kind=kind,
        x=left,
        y=top,
        width=right - left,
        height=bottom - top,
        confidence=None if confidence is None else float(confidence),
    )


def _fallback(time_us, faces, warnings, *, enabled=True):
    regions = []
    if enabled:
        for face in faces[:8]:
            face = FaceBox.model_validate(face.model_dump() if hasattr(face, "model_dump") else face)
            regions.append(LandmarkRegion(kind="face", **face.model_dump()))
    return LandmarkSample(
        time_us=time_us,
        provider="disabled" if not enabled else "haar_fallback" if regions else "unavailable",
        face_available=bool(regions),
        boxes=regions,
        warnings=sorted(set(warnings))[:16],
    )


def _times(times):
    if (
        not isinstance(times, tuple)
        or len(times) > MAX_FRAMES
        or any(type(value) is not int or not 0 <= value <= 14_400_000_000 for value in times)
        or list(times) != sorted(set(times))
    ):
        raise ValueError("Invalid subject sample timestamps")
    return times


class VisualLandmarkService:
    """A batch has one disposable CPU inference process and a hard wall deadline."""

    def __init__(
        self,
        *,
        enabled=True,
        face_model_path=None,
        face_model_sha256=None,
        pose_model_path=None,
        pose_model_sha256=None,
        offline_verified=False,
        timeout_seconds=30,
        cpu_threads=2,
    ):
        if (
            type(enabled) is not bool
            or type(offline_verified) is not bool
            or type(cpu_threads) is not int
            or not 1 <= cpu_threads <= 4
            or type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 30
        ):
            raise ValueError("Invalid subject analysis configuration")
        self.enabled = enabled
        self.offline_verified = offline_verified
        self.timeout_seconds = timeout_seconds
        self.cpu_threads = cpu_threads
        self.face_model_path = face_model_path
        self.face_model_sha256 = face_model_sha256
        self.pose_model_path = pose_model_path
        self.pose_model_sha256 = pose_model_sha256
        self._face = self._pose = self._mp = None
        self._initialized = False
        self._hashes = {}
        self._warnings = []
        # Operational measurements are separate from the canonical evidence.
        self.last_process_metrics = None

    @classmethod
    def from_settings(cls, settings, *, offline_verified=None):
        return cls(
            enabled=getattr(settings, "mediapipe_enabled", True),
            face_model_path=getattr(settings, "mediapipe_face_model_path", None),
            face_model_sha256=getattr(settings, "mediapipe_face_model_sha256", None),
            pose_model_path=getattr(settings, "mediapipe_pose_model_path", None),
            pose_model_sha256=getattr(settings, "mediapipe_pose_model_sha256", None),
            offline_verified=getattr(settings, "visual_offline_verified", False)
            if offline_verified is None
            else offline_verified,
            timeout_seconds=min(30, getattr(settings, "visual_analysis_timeout_seconds", 30)),
            cpu_threads=getattr(settings, "visual_cpu_threads", 2),
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        for detector in (self._face, self._pose):
            if detector is not None:
                try:
                    detector.close()
                except Exception:
                    pass
        self._face = self._pose = self._mp = None
        self._hashes = {}
        self._initialized = False

    def _model(self, kind, path, digest):
        warning = f"MEDIAPIPE_{kind.upper()}_MODEL_UNAVAILABLE"
        if path is None or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            self._warnings.append(warning)
            return None
        try:
            path = Path(path)
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise OSError
            with path.open("rb") as stream:
                contents = stream.read(MAX_MODEL_BYTES + 1)
        except (OSError, TypeError, ValueError):
            self._warnings.append(warning)
            return None
        if (
            not contents
            or len(contents) > MAX_MODEL_BYTES
            or hashlib.sha256(contents).hexdigest() != digest
        ):
            self._warnings.append(f"MEDIAPIPE_{kind.upper()}_MODEL_UNVERIFIED")
            return None
        # Passing verified bytes prevents a later path substitution (TOCTOU).
        return contents

    def _initialize(self):
        if self._initialized:
            return
        self._initialized = True
        self._warnings = []
        if not self.enabled:
            self._warnings.append("MEDIAPIPE_DISABLED")
            return
        if not self.offline_verified:
            self._warnings.append("MEDIAPIPE_OFFLINE_GUARD_REQUIRED")
            return
        face = self._model("face", self.face_model_path, self.face_model_sha256)
        pose = self._model("pose", self.pose_model_path, self.pose_model_sha256)
        if face is None and pose is None:
            return
        try:
            mp = importlib.import_module("mediapipe")
            base = mp.tasks.BaseOptions
            vision = mp.tasks.vision
            self._mp = mp
        except Exception:
            self._warnings.append("MEDIAPIPE_UNAVAILABLE")
            return
        if face is not None:
            try:
                self._face = vision.FaceDetector.create_from_options(
                    vision.FaceDetectorOptions(
                        base_options=base(model_asset_buffer=face, delegate=base.Delegate.CPU),
                        running_mode=vision.RunningMode.IMAGE,
                        min_detection_confidence=0.6,
                    )
                )
                self._hashes["face"] = self.face_model_sha256
            except Exception:
                self._warnings.append("MEDIAPIPE_FACE_INITIALIZATION_FAILED")
        if pose is not None:
            try:
                self._pose = vision.PoseLandmarker.create_from_options(
                    vision.PoseLandmarkerOptions(
                        base_options=base(model_asset_buffer=pose, delegate=base.Delegate.CPU),
                        running_mode=vision.RunningMode.IMAGE,
                        num_poses=2,
                        min_pose_detection_confidence=0.6,
                        min_pose_presence_confidence=0.6,
                        output_segmentation_masks=False,
                    )
                )
                self._hashes["pose"] = self.pose_model_sha256
            except Exception:
                self._warnings.append("MEDIAPIPE_POSE_INITIALIZATION_FAILED")

    def analyze_rgb(self, rgb, time_us, *, fallback_faces=()):
        """Raw inference for the isolated child; callers use analyze_samples instead."""
        _times((time_us,))
        shape = getattr(rgb, "shape", ())
        if (
            len(shape) != 3
            or shape[2] != 3
            or not 24 <= shape[0] <= 640
            or not 24 <= shape[1] <= 640
            or getattr(getattr(rgb, "dtype", None), "name", None) != "uint8"
        ):
            raise ValueError("Invalid bounded RGB subject sample")
        self._initialize()
        if self._face is None and self._pose is None:
            return _fallback(time_us, fallback_faces, self._warnings, enabled=self.enabled)
        warnings = list(self._warnings)
        regions = []
        try:
            image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
            if self._face is not None:
                result = self._face.detect(image)
                detections = sorted(
                    result.detections,
                    key=lambda d: _finite(d.categories[0].score) or 0.0 if d.categories else 0.0,
                    reverse=True,
                )[:8]
                height, width = shape[:2]
                for detection in detections:
                    score = _finite(detection.categories[0].score) if detection.categories else None
                    if score is None or not 0.6 <= score <= 1:
                        continue
                    box = detection.bounding_box
                    region = _region(
                        "face",
                        box.origin_x / width,
                        box.origin_y / height,
                        (box.origin_x + box.width) / width,
                        (box.origin_y + box.height) / height,
                        score,
                    )
                    if region is None:
                        continue
                    regions.append(region)
                    head = _region(
                        "head",
                        region.x - region.width * 0.15,
                        region.y - region.height * 0.35,
                        region.x + region.width * 1.15,
                        region.y + region.height * 1.10,
                        score,
                    )
                    if head is not None:
                        regions.append(head)
                        warnings.append("HEAD_BOUNDS_ESTIMATED_FROM_FACE")
            if self._pose is not None:
                result = self._pose.detect(image)
                for pose in result.pose_landmarks[:2]:
                    visible = {}
                    for index, point in enumerate(pose[:33]):
                        x, y = _finite(point.x), _finite(point.y)
                        visibility = _finite(getattr(point, "visibility", None))
                        presence = _finite(getattr(point, "presence", None))
                        scores = [score for score in (visibility, presence) if score is not None]
                        if (
                            x is not None
                            and y is not None
                            and scores
                            and all(0.6 <= score <= 1 for score in scores)
                            and 0 <= x <= 1
                            and 0 <= y <= 1
                        ):
                            visible[index] = (x, y, min(scores))
                    if len(visible) >= 6 and {11, 12} <= visible.keys():
                        points = list(visible.values())
                        region = _region(
                            "body",
                            min(point[0] for point in points) - 0.02,
                            min(point[1] for point in points) - 0.02,
                            max(point[0] for point in points) + 0.02,
                            max(point[1] for point in points) + 0.02,
                            min(point[2] for point in points),
                        )
                        if region is not None:
                            regions.append(region)
            mark("mediapipe-landmarks")
            return LandmarkSample(
                time_us=time_us,
                provider="mediapipe_tasks",
                face_available=self._face is not None,
                body_available=self._pose is not None,
                boxes=regions[:20],
                model_hashes=dict(self._hashes),
                warnings=sorted(set(warnings))[:16],
            )
        except Exception:
            return _fallback(
                time_us, fallback_faces, [*warnings, "MEDIAPIPE_ANALYSIS_FAILED"]
            )

    def _configuration(self):
        return {
            "enabled": self.enabled,
            "offline_verified": self.offline_verified,
            "face_model_path": None
            if self.face_model_path is None
            else str(self.face_model_path),
            "face_model_sha256": self.face_model_sha256,
            "pose_model_path": None
            if self.pose_model_path is None
            else str(self.pose_model_path),
            "pose_model_sha256": self.pose_model_sha256,
            "timeout_seconds": self.timeout_seconds,
            "cpu_threads": self.cpu_threads,
        }

    def analyze_samples(self, images, times, *, check=lambda: None, fallback_faces=()):
        self.last_process_metrics = None
        times = _times(times)
        if (
            not isinstance(images, tuple)
            or len(images) != len(times)
            or any(
                type(image) is not bytes
                or not 4 <= len(image) <= MAX_JPEG_BYTES
                or not image.startswith(b"\xff\xd8")
                or not image.endswith(b"\xff\xd9")
                for image in images
            )
        ):
            raise ValueError("Invalid bounded JPEG subject batch")
        if not fallback_faces:
            fallback_faces = tuple(() for _ in times)
        if not isinstance(fallback_faces, tuple) or len(fallback_faces) != len(times):
            raise ValueError("Invalid fallback face batch")
        for faces in fallback_faces:
            if not isinstance(faces, tuple) or len(faces) > 20:
                raise ValueError("Invalid fallback face batch")
            for face in faces:
                FaceBox.model_validate(face.model_dump() if hasattr(face, "model_dump") else face)
        check()
        if not times:
            return ()

        outcome = None

        def fallback(code):
            nonlocal outcome
            outcome = code
            return tuple(
                _fallback(t, faces, [code], enabled=self.enabled)
                for t, faces in zip(times, fallback_faces, strict=True)
            )

        if not self.enabled:
            return fallback("MEDIAPIPE_DISABLED")
        if not self.offline_verified:
            return fallback("MEDIAPIPE_OFFLINE_GUARD_REQUIRED")
        if self.face_model_path is None and self.pose_model_path is None:
            return fallback("MEDIAPIPE_MODELS_UNAVAILABLE")
        try:
            monitor = importlib.import_module("psutil")
        except ImportError:
            return fallback("MEDIAPIPE_MEMORY_MONITOR_UNAVAILABLE")
        payload = json.dumps(
            {
                "configuration": self._configuration(),
                "images": [base64.b64encode(image).decode("ascii") for image in images],
                "times": list(times),
                "fallback_faces": [
                    [face.model_dump() if hasattr(face, "model_dump") else face for face in faces]
                    for faces in fallback_faces
                ],
            },
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        if len(payload) > MAX_INPUT_BYTES:
            raise ValueError("Subject batch exceeds transport limit")
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in {
                "PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TMP", "TEMP",
                "PYTHONPATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL",
            }
        }
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            environment[key] = str(self.cpu_threads)
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        # Writable caches belong to the caller's ephemeral temp mount. These
        # variables address import diagnostics, not network telemetry consent.
        temporary = os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"
        environment["MPLCONFIGDIR"] = str(Path(temporary) / "mpl")
        environment["XDG_CACHE_HOME"] = str(Path(temporary) / "cache")
        process = None
        reader = writer = None
        output = bytearray()
        excessive = threading.Event()
        write_failed = threading.Event()
        started = time.monotonic()
        deadline = started + self.timeout_seconds
        peak_rss = 0

        def write_input():
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except (OSError, ValueError):
                write_failed.set()

        def read_output():
            try:
                while chunk := process.stdout.read(4096):
                    if len(output) + len(chunk) > MAX_OUTPUT_BYTES:
                        excessive.set()
                        return
                    output.extend(chunk)
            except (OSError, ValueError):
                excessive.set()

        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "workers.ai_editor.landmark_worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            reader = threading.Thread(target=read_output, daemon=True)
            writer = threading.Thread(target=write_input, daemon=True)
            reader.start()
            writer.start()
            child = monitor.Process(process.pid)
            while True:
                # Caller cancellation / global budgets propagate unchanged.
                check()
                if excessive.is_set():
                    return fallback("MEDIAPIPE_OUTPUT_LIMIT")
                if time.monotonic() >= deadline:
                    return fallback("MEDIAPIPE_ANALYSIS_TIMEOUT")
                if process.poll() is not None:
                    break
                try:
                    rss = child.memory_info().rss
                except monitor.NoSuchProcess:
                    continue
                except (monitor.AccessDenied, OSError):
                    return fallback("MEDIAPIPE_MEMORY_MONITOR_UNAVAILABLE")
                peak_rss = max(peak_rss, rss)
                if rss > MAX_RSS_BYTES:
                    return fallback("MEDIAPIPE_MEMORY_LIMIT")
                time.sleep(0.05)
            reader.join(timeout=1)
            writer.join(timeout=1)
            if reader.is_alive() or excessive.is_set():
                return fallback("MEDIAPIPE_OUTPUT_LIMIT")
            if process.returncode != 0 or write_failed.is_set():
                return fallback("MEDIAPIPE_ANALYSIS_FAILED")
            try:
                batch = LandmarkBatch.model_validate_json(output)
                if tuple(sample.time_us for sample in batch.samples) != times:
                    raise ValueError("Subject batch timestamps changed")
                expected_hashes = {
                    "face": self.face_model_sha256,
                    "pose": self.pose_model_sha256,
                }
                if any(
                    digest != expected_hashes[kind]
                    for sample in batch.samples
                    for kind, digest in sample.model_hashes.items()
                ):
                    raise ValueError("Subject model provenance changed")
            except Exception:
                return fallback("MEDIAPIPE_RESPONSE_INVALID")
            check()
            outcome = "completed"
            mark("mediapipe-landmarks")
            return tuple(batch.samples)
        except (OSError, subprocess.SubprocessError):
            return fallback("MEDIAPIPE_ANALYSIS_FAILED")
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=1)
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except (OSError, ValueError):
                            pass
                for thread in (reader, writer):
                    if thread is not None:
                        thread.join(timeout=1)
                self.last_process_metrics = {
                    "elapsed_seconds": time.monotonic() - started,
                    "peak_child_rss_bytes": peak_rss or None,
                    "rss_scope": "sampled_child_process_only",
                    "rss_sampling_interval_seconds": 0.05,
                    "rss_limit_bytes": MAX_RSS_BYTES,
                    "timeout_seconds": self.timeout_seconds,
                    "status": outcome or "interrupted",
                }
