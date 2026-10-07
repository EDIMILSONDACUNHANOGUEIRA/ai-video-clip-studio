"""Bounded optional visual experiments from an immutable finished export.

CPU costs are explicit: one SAM2 mask, one x4 restored frame, or a 0.5s
256px RIFE preview. None replaces the primary MP4 or changes the saved EDL.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
from PIL import Image

from backend.schemas.landmarks import LandmarkBatch
from workers.advanced.quality import media_sha256, sample_times
from workers.ai_editor.landmarks import VisualLandmarkService
from workers.model_manager.usage import mark
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaProbe


def _png(jpeg):
    with Image.open(io.BytesIO(jpeg)) as picture:
        stream = io.BytesIO()
        picture.convert("RGB").save(stream, format="PNG")
        return stream.getvalue()


class ProfessionalVideoTools:
    def __init__(self, settings, workspace, *, check=lambda: None):
        self.settings, self.workspace, self.check = settings, Path(workspace), check
        self.runner = FFmpegRunner(settings.ffmpeg_path, settings.ffprobe_path,
                                   min(120, settings.advanced_video_timeout_seconds),
                                   cpu_threads=settings.media_cpu_threads)

    def remaining(self):
        self.check()
        self.runner._remaining_timeout()

    def frame(self, source, time_us):
        self.check()
        content = self.runner._run([
            self.runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin",
            "-protocol_whitelist", "file,pipe", "-ss", f"{time_us / 1e6:.6f}",
            "-i", str(source), "-map", "0:v:0", "-an", "-frames:v", "1",
            "-vf", "scale=w='max(2,trunc(iw*min(1,256/max(iw,ih))/2)*2)':h='max(2,trunc(ih*min(1,256/max(iw,ih))/2)*2)',setsar=1",
            "-q:v", "3", "-map_metadata", "-1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
        ], code="ADVANCED_SAMPLE_FAILED", phase="advanced_preview")
        if not 4 <= len(content) <= 180_000 or not content.startswith(b"\xff\xd8") or not content.endswith(b"\xff\xd9"):
            raise MediaError("ADVANCED_SAMPLE_INVALID", "A amostra visual não pôde ser validada.")
        return content

    def run(self, source, options, *, clip_id, revision_id, clip_index=1):
        source = Path(source)
        selected = [key for key in ("object_tracking", "segment_subject", "upscale", "interpolate") if getattr(options, key)]
        if not selected:
            return [], {}
        self.check()
        before = media_sha256(source, check=self.check)
        report = {"version": "professional-video-v1", "scope": "bounded_cpu_preview", "source_sha256": before,
                  "primary_export_unchanged": True, "tools": {}, "artifacts": []}
        items = []
        scope = {"clip_id": str(clip_id), "revision_id": str(revision_id)}
        duration = MediaProbe(self.runner).inspect(source)["duration_us"]
        middle = min(max(0, duration // 2), max(0, duration - 50_000))
        jpeg = None

        def artifact(tool, content, suffix, mime, details=None):
            identifier = str(uuid4())
            destination = self.workspace / f"{tool}-{uuid4().hex}{suffix}"
            if isinstance(content, Path):
                destination = content
            else:
                with destination.open("xb") as stream:
                    stream.write(content)
            details = details or {}
            descriptor = {"id": identifier, "content_url": f"/v1/artifacts/{identifier}/content", "tool": tool, **details}
            items.append({"id": identifier, "kind": f"{tool}_{clip_index}", "path": str(destination), "mime_type": mime,
                          "metadata": {**scope, **details, "provider": tool, "source_sha256": before}})
            report["artifacts"].append(descriptor)

        with self.runner.total_budget(min(120, self.settings.advanced_video_timeout_seconds)):
            for tool in selected:
                self.check()
                try:
                    if not self.settings.advanced_offline_verified:
                        report["tools"][tool] = {"applied": False, "reason": "offline_guard_required"}
                        continue
                    if tool == "object_tracking":
                        from workers.advanced.tracking import SampledTrackingService
                        times = tuple(sample_times(duration)[:8])
                        samples = tuple(self.frame(source, t) for t in times)
                        with VisualLandmarkService.from_settings(self.settings) as detector:
                            landmarks = detector.analyze_samples(samples, times, check=self.remaining)
                        tracking = SampledTrackingService.from_settings(self.settings).analyze(LandmarkBatch(samples=list(landmarks)), check=self.remaining)
                        public = tracking.model_dump(mode="json")
                        report["tools"][tool] = {**public, "applied": tracking.available, "timeline": "export_output_us"}
                    elif tool == "segment_subject":
                        from workers.advanced.segmentation import SubjectSegmentationService
                        jpeg = jpeg or self.frame(source, middle)
                        output = SubjectSegmentationService.from_settings(self.settings).segment(jpeg, options.subject_region, time_us=middle, check=self.remaining)
                        report["tools"][tool] = {**output["report"], "applied": output["report"]["available"], "scope": "one_output_frame"}
                        if output["mask_png"] is not None:
                            artifact("sam2_mask", output["mask_png"], ".png", "image/png", {"output_time_us": middle})
                            artifact("sam2_overlay", output["overlay_png"], ".png", "image/png", {"output_time_us": middle})
                    elif tool == "upscale":
                        from workers.advanced.restoration import RealESRGANRestoration
                        jpeg = jpeg or self.frame(source, middle)
                        first = self.workspace / f"restore-input-{uuid4().hex}.png"
                        with first.open("xb") as stream:
                            stream.write(_png(jpeg))
                        destination = self.workspace / f"restored-{uuid4().hex}.png"
                        output, restored = RealESRGANRestoration.from_settings(self.settings).enhance(first, destination, work_directory=self.workspace, check=self.remaining)
                        report["tools"][tool] = {**restored.model_dump(mode="json"), "scope": "one_downscaled_output_frame", "output_time_us": middle}
                        if output is not None:
                            artifact("realesrgan", output, ".png", "image/png", {"output_time_us": middle, "scope": "frame_preview"})
                    else:
                        output, result = self.interpolate(source, duration, middle)
                        report["tools"][tool] = result
                        if output is not None:
                            artifact("rife", output, ".mp4", "video/mp4", {"fps": 60, "scope": "short_preview", "duration_us": result["duration_us"]})
                except MediaAbort:
                    raise
                except (ValueError, OSError, MediaError):
                    self.check()
                    report["tools"][tool] = {"applied": False, "reason": "bounded_preview_unavailable"}
        if media_sha256(source, check=self.check) != before:
            raise MediaError("ADVANCED_SOURCE_CHANGED", "O export mudou durante a análise adicional.")
        content = json.dumps(report, ensure_ascii=False, allow_nan=False).encode()
        identifier = str(uuid4())
        destination = self.workspace / f"visual-report-{uuid4().hex}.json"
        with destination.open("xb") as stream:
            stream.write(content)
        items.append({"id": identifier, "kind": f"visual_report_{clip_index}", "path": str(destination), "mime_type": "application/json", "metadata": scope})
        return items, {"advanced_video": report}

    def interpolate(self, source, duration, middle):
        from workers.advanced.interpolation import RifeInterpolation
        provider = RifeInterpolation.from_settings(self.settings)
        result = {"provider": "rife_ncnn_cpu", "applied": False, "reason": provider.readiness(), "scope": "0.5s_256px_preview", "warnings": ["synthetic_frames_require_visual_review"]}
        if result["reason"] != "ready":
            return None, result
        frame_count = min(15, duration * 30 // 1_000_000)
        if frame_count < 2:
            result["reason"] = "preview_too_short"
            return None, result
        preview_us = frame_count * 1_000_000 // 30
        start_us = max(0, min(middle - preview_us // 2, duration - preview_us))
        directory = self.workspace / ("rife-preview-" + uuid4().hex)
        directory.mkdir(mode=0o700)
        self.runner._run([
            self.runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n", "-protocol_whitelist", "file,pipe",
            "-ss", f"{start_us / 1e6:.6f}", "-i", str(source), "-an", "-frames:v", str(frame_count),
            "-vf", "scale=w='max(2,trunc(iw*min(1,256/max(iw,ih))/2)*2)':h='max(2,trunc(ih*min(1,256/max(iw,ih))/2)*2)',setsar=1,fps=30,format=rgb24",
            "-map_metadata", "-1", str(directory / "input-%03d.png"),
        ], code="RIFE_FRAMES_FAILED", phase="advanced_preview")
        inputs = sorted(directory.glob("input-*.png"))
        if len(inputs) != frame_count:
            raise ValueError("Preview frame count mismatch")
        cuts, interpolated = 0, 0
        for index, first in enumerate(inputs):
            self.check()
            self.runner._remaining_timeout()
            with (directory / f"output-{index * 2:03d}.png").open("xb") as target:
                target.write(first.read_bytes())
            second = inputs[min(index + 1, len(inputs) - 1)]
            midpoint = directory / f"output-{index * 2 + 1:03d}.png"
            with Image.open(first) as a, Image.open(second) as b:
                difference = float(np.mean(np.abs(np.asarray(a, dtype=np.float32) - np.asarray(b, dtype=np.float32)))) / 255
            if index == len(inputs) - 1 or difference > 0.3:
                cuts += int(difference > 0.3)
                with midpoint.open("xb") as target:
                    target.write(first.read_bytes())
            else:
                output, _ = provider.midpoint(first, second, midpoint, work_directory=directory, check=self.remaining)
                if output is None:
                    result["reason"] = "midpoint_unavailable"
                    return None, result
                interpolated += 1
        destination = directory / "preview-60fps.mp4"
        self.runner._run([
            self.runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n",
            "-framerate", "60", "-start_number", "0", "-i", str(directory / "output-%03d.png"),
            "-ss", f"{start_us / 1e6:.6f}", "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:v:0", "-map", "1:a:0?", "-t", f"{preview_us / 1e6:.6f}",
            "-c:v", "libx264", "-threads", str(self.settings.media_cpu_threads), "-preset", "ultrafast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-map_metadata", "-1", "-movflags", "+faststart", str(destination),
        ], code="RIFE_PREVIEW_FAILED", phase="advanced_preview")
        metadata = MediaProbe(self.runner).inspect(destination)
        self.runner.decode(destination)
        if metadata["avg_frame_rate"] != "60/1" or abs(metadata["duration_us"] - preview_us) > 60_000:
            raise ValueError("Interpolated preview invalid")
        result.update(applied=True, reason="applied", start_us=start_us, duration_us=preview_us, fps=60,
                      interpolated_midpoints=interpolated, high_frame_difference_pairs_skipped=cuts,
                      output_sha256=hashlib.sha256(destination.read_bytes()).hexdigest())
        mark("rife-v4-6")
        return destination, result
