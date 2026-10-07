"""Measure explicitly selected public/fictitious media; never infer online."""

import argparse
import hashlib
import json
import os
import time
from pathlib import Path

from backend.schemas.understanding import VisualContext, VisualFrame
from workers.ai_editor.landmarks import MAX_FRAMES, VisualLandmarkService
from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent


def main():
    parser = argparse.ArgumentParser(description="Offline sampled subject-layout benchmark")
    parser.add_argument("--image", type=Path, default=os.getenv("STUDIO_TEST_FACE_IMAGE"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--face-model", default=os.getenv("STUDIO_MEDIAPIPE_FACE_MODEL_PATH"))
    parser.add_argument("--face-sha256", default=os.getenv("STUDIO_MEDIAPIPE_FACE_MODEL_SHA256"))
    parser.add_argument("--pose-model", default=os.getenv("STUDIO_MEDIAPIPE_POSE_MODEL_PATH"))
    parser.add_argument("--pose-sha256", default=os.getenv("STUDIO_MEDIAPIPE_POSE_MODEL_SHA256"))
    parser.add_argument("--offline-verified", action="store_true")
    args = parser.parse_args()
    offline = args.offline_verified or os.getenv("STUDIO_TEST_VISUAL_OFFLINE") == "1"
    if not offline:
        parser.error("An explicitly verified network-isolated execution is required")
    if not args.image or not args.image.is_file() or not 1 <= args.frames <= MAX_FRAMES:
        parser.error("Select an existing public/fictitious fixture and one to eight frames")
    if not all((args.face_model, args.face_sha256, args.pose_model, args.pose_sha256)):
        parser.error("Select both approved local model files and their SHA-256 digests")
    # No overwrite, directory cleanup, source mutation or model downloads.
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        try:
            import cv2

            started = time.monotonic()
            bgr = cv2.imread(str(args.image), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError("FIXTURE_DECODE_FAILED")
            height, width = bgr.shape[:2]
            ratio = min(320 / width, 320 / height)
            width, height = max(24, round(width * ratio)), max(24, round(height * ratio))
            bgr = cv2.resize(bgr, (width, height))
            okay, jpeg = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not okay:
                raise ValueError("FIXTURE_ENCODE_FAILED")
            image = jpeg.tobytes()
            times = tuple(index * 1_000_000 for index in range(args.frames))
            with VisualLandmarkService(
                offline_verified=True,
                face_model_path=args.face_model, face_model_sha256=args.face_sha256,
                pose_model_path=args.pose_model, pose_model_sha256=args.pose_sha256,
            ) as service:
                samples = service.analyze_samples((image,) * args.frames, times)
                metrics = service.last_process_metrics
            visual = VisualContext(frames=[VisualFrame(
                time_us=sample.time_us, reasons=["coverage"], brightness=0.5,
                sha256=hashlib.sha256(image).hexdigest(), landmarks=sample,
            ) for sample in samples])
            layout = SubjectAwareLayoutAgent().configure(
                "Minimal", visual, {"mode": "fit"}, width, height,
                0, max(1_000_000, args.frames * 1_000_000),
            )
            result = {
                "version": "subject-layout-benchmark-v1",
                "fixture_sha256": hashlib.sha256(args.image.read_bytes()).hexdigest(),
                "scope": "repeated_public_or_fictitious_still_not_continuous_tracking",
                "elapsed_seconds": time.monotonic() - started,
                "process": metrics,
                "frames": [{
                    "time_us": sample.time_us, "provider": sample.provider,
                    "face_available": sample.face_available, "body_available": sample.body_available,
                    "region_counts": {
                        kind: sum(region.kind == kind for region in sample.boxes)
                        for kind in ("face", "head", "body")
                    },
                    "model_hashes": sample.model_hashes, "warnings": sample.warnings,
                } for sample in samples],
                "layout": {
                    "changed": layout.changed, "reason": layout.reason,
                    "caption_x": layout.style["x"], "caption_y": layout.style["y"],
                    "candidates_checked": layout.candidates_checked,
                    "observed_region_count": len(layout.observed_regions),
                    "warnings": layout.warnings,
                },
                "acceptance_passed": all(
                    sample.provider == "mediapipe_tasks" and sample.face_available
                    and sample.body_available and any(region.kind == "face" for region in sample.boxes)
                    for sample in samples
                ),
            }
            json.dump(result, output, ensure_ascii=False, allow_nan=False, indent=2)
            output.write("\n")
            return 0 if result["acceptance_passed"] else 1
        except Exception:
            json.dump({"version": "subject-layout-benchmark-v1", "acceptance_passed": False,
                       "error": "LOCAL_SUBJECT_BENCHMARK_FAILED"}, output)
            output.write("\n")
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
