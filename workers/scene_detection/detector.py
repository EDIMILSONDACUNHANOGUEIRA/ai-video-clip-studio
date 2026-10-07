"""Sample HSV histograms from a validated local proxy, with bounded decoding."""

from math import isfinite
from pathlib import Path

import cv2

from workers.scoring.control import AnalysisError, Budget, finite_number, positive_duration

VERSION = "hsv-scenes-v1"


class SceneDetector:
    def __init__(
        self,
        *,
        sample_fps=2.0,
        threshold=0.4,
        min_scene_us=1_000_000,
        max_duration_us=7_200_000_000,
        max_decoded_frames=500_000,
        max_samples=20_000,
    ):
        if (
            not finite_number(sample_fps)
            or not 0 < sample_fps <= 10
            or not finite_number(threshold)
            or not 0 < threshold <= 1
        ):
            raise AnalysisError("INVALID_SCENE_CONFIGURATION")
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
            for value in (min_scene_us, max_duration_us, max_decoded_frames, max_samples)
        ):
            raise AnalysisError("INVALID_SCENE_CONFIGURATION")
        self.sample_fps, self.threshold, self.min_scene_us = sample_fps, threshold, min_scene_us
        self.max_duration_us, self.max_decoded_frames, self.max_samples = (
            max_duration_us,
            max_decoded_frames,
            max_samples,
        )

    @staticmethod
    def histogram(frame):
        height, width = frame.shape[:2]
        if height < 1 or width < 1:
            raise AnalysisError("INVALID_VIDEO_FRAME")
        target_width = min(width, 320)
        small = cv2.resize(frame, (target_width, max(1, round(height * target_width / width))))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        # Include V so grayscale/black/white transitions remain observable.
        hist = cv2.calcHist([hsv], [0, 1, 2], None, [16, 8, 8], [0, 180, 0, 256, 0, 256])
        return cv2.normalize(hist, hist, alpha=1, norm_type=cv2.NORM_L1)

    def detect(self, path: Path, *, duration_us: int, budget: Budget | None = None) -> dict:
        duration_us = positive_duration(duration_us)
        budget = budget or Budget.start()
        budget.check()
        if duration_us > self.max_duration_us:
            raise AnalysisError("VIDEO_ANALYSIS_LIMIT")
        capture = cv2.VideoCapture(str(path))
        try:
            if not capture.isOpened():
                raise AnalysisError("VIDEO_ANALYSIS_FAILED")
            fps = capture.get(cv2.CAP_PROP_FPS)
            declared_frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
            width, height = (
                capture.get(cv2.CAP_PROP_FRAME_WIDTH),
                capture.get(cv2.CAP_PROP_FRAME_HEIGHT),
            )
            if (
                not isfinite(fps)
                or not 0 < fps <= 240
                or not isfinite(declared_frames)
                or declared_frames < 1
            ):
                raise AnalysisError("INVALID_VIDEO_TIMING")
            if not isfinite(width) or not isfinite(height) or width < 1 or height < 1:
                raise AnalysisError("INVALID_VIDEO_FRAME")
            if declared_frames > self.max_decoded_frames or width * height > 16_777_216:
                raise AnalysisError("VIDEO_ANALYSIS_LIMIT")
            stride = max(1, round(fps / self.sample_fps))
            boundaries = [(0, 0.0)]
            previous = None
            frames = samples = 0
            while True:
                budget.check()
                ok, frame = capture.read()
                budget.check()
                if not ok:
                    break
                if frames >= self.max_decoded_frames:
                    raise AnalysisError("VIDEO_ANALYSIS_LIMIT")
                timestamp_us = round(frames * 1_000_000 / fps)
                if timestamp_us >= duration_us:
                    break
                if frames % stride == 0:
                    samples += 1
                    if samples > self.max_samples:
                        raise AnalysisError("VIDEO_ANALYSIS_LIMIT")
                    current = self.histogram(frame)
                    if previous is not None:
                        change = float(
                            cv2.compareHist(previous, current, cv2.HISTCMP_BHATTACHARYYA)
                        )
                        if not isfinite(change):
                            raise AnalysisError("INVALID_VISUAL_SIGNAL")
                        change = min(1.0, max(0.0, change))
                        if (
                            change >= self.threshold
                            and timestamp_us - boundaries[-1][0] >= self.min_scene_us
                        ):
                            boundaries.append((timestamp_us, change))
                    previous = current
                frames += 1
            if frames == 0:
                raise AnalysisError("VIDEO_ANALYSIS_FAILED")
            observed_end = min(duration_us, round(frames * 1_000_000 / fps))
            # A tiny final fragment belongs to its preceding scene.
            if len(boundaries) > 1 and observed_end - boundaries[-1][0] < self.min_scene_us:
                boundaries.pop()
            scenes = [
                {
                    "start_us": start,
                    "end_us": boundaries[index + 1][0]
                    if index + 1 < len(boundaries)
                    else observed_end,
                    "change_score": round(score, 6),
                }
                for index, (start, score) in enumerate(boundaries)
            ]
            return {
                "scenes": scenes,
                "version": VERSION,
                "sample_count": samples,
                "decoded_frames": frames,
                "observed_duration_us": observed_end,
            }
        except cv2.error as exc:
            raise AnalysisError("VIDEO_ANALYSIS_FAILED") from exc
        finally:
            capture.release()
