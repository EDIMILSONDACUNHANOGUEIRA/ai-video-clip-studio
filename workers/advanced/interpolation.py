"""Offline RIFE CPU midpoint provider. It never changes the original export."""
from pathlib import Path
from uuid import uuid4

from PIL import Image

from workers.advanced.audio.runtime import file_digest, run_bounded, verified

BINARY_SHA = "5c256556195216ddfca103073b0fd37e33e154c8aa40666775fcae8d6a6580b4"
MODEL_FILES = {
    "flownet.bin": "f334ed2260149ce0188a6dcf049844e8b0cdd912e01cbcfb63553157d2508958",
    "flownet.param": "724569596bcd1e7b9fa50455c604777ebed99746d2ef40aa86e31b5725f1053c",
}


class RifeInterpolation:
    def __init__(self, settings):
        self.settings = settings

    @classmethod
    def from_settings(cls, settings):
        return cls(settings)

    def readiness(self):
        s = self.settings
        if not getattr(s, "rife_enabled", False):
            return "disabled"
        if not getattr(s, "advanced_offline_verified", False):
            return "offline_guard_required"
        try:
            if s.rife_binary_sha256 != BINARY_SHA:
                return "unsupported_binary"
            verified(s.rife_binary_path, BINARY_SHA, 16 * 1024**2)
            root = Path(s.rife_model_directory)
            if not root.is_absolute() or root.name != "rife-v4.6":
                return "unsupported_model_directory"
            for name, checksum in MODEL_FILES.items():
                verified(root / name, checksum, 12 * 1024**2)
        except (OSError, ValueError, TypeError, AttributeError):
            return "model_or_binary_unverified"
        return "ready"

    def midpoint(self, first, second, destination, *, work_directory, check=lambda: None):
        check()
        first, second, destination = Path(first), Path(second), Path(destination)
        if destination.exists() or destination in (first, second) or not destination.parent.is_dir():
            raise ValueError("Interpolation requires a new output")
        dimensions = []
        hashes = []
        for path in (first, second):
            hashes.append(file_digest(path, maximum=2 * 1024**2))
            with Image.open(path) as picture:
                if picture.format != "PNG" or picture.mode != "RGB" or max(picture.size) > 640 or min(picture.size) < 16:
                    raise ValueError("Expected bounded RGB PNG frames")
                dimensions.append(picture.size)
        if dimensions[0] != dimensions[1]:
            raise ValueError("Frame dimensions must match")
        report = {"provider": "rife_ncnn_cpu", "applied": False, "reason": self.readiness(), "input_sha256": hashes, "output_size": list(dimensions[0]), "model": "rife-v4.6", "scope": "two_frame_midpoint", "warnings": ["generated_pixels_require_visual_review"]}
        if report["reason"] != "ready":
            return None, report
        attempt = Path(work_directory) / ("rife-" + uuid4().hex)
        attempt.mkdir(mode=0o700)
        output = attempt / "midpoint.png"
        reason, measurements = run_bounded([
            str(self.settings.rife_binary_path), "-0", str(first), "-1", str(second),
            "-o", str(output), "-m", str(self.settings.rife_model_directory),
            "-g", "-1", "-j", "1:1:1",
        ], directory=attempt, timeout_seconds=min(120, self.settings.advanced_video_timeout_seconds),
            check=check, output_path=output, output_limit=4 * 1024**2)
        report["measurements"] = measurements
        if reason != "completed":
            report["reason"] = reason
            return None, report
        try:
            with Image.open(output) as picture:
                picture.load()
                if picture.format != "PNG" or picture.size != dimensions[0]:
                    raise ValueError("Invalid midpoint output")
            if any(file_digest(path, maximum=2 * 1024**2) != digest for path, digest in zip((first, second), hashes, strict=True)):
                raise ValueError("Interpolation source changed")
            content = output.read_bytes()
            with destination.open("xb") as target:
                target.write(content)
        except (OSError, ValueError):
            report["reason"] = "output_invalid"
            return None, report
        report.update(applied=True, reason="applied", output_sha256=file_digest(destination, maximum=4 * 1024**2))
        return destination, report
