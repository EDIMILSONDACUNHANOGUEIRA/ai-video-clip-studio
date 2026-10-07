"""ByteTrack two-stage association of existing sampled detections, not identity."""
import importlib.util
from types import SimpleNamespace

from backend.schemas.advanced_visual import TrackedRegion, TrackingReport, TrackingSample
from backend.schemas.landmarks import LandmarkBatch


class SampledTrackingService:
    def __init__(self, *, enabled=False, offline_verified=False):
        if type(enabled) is not bool or type(offline_verified) is not bool:
            raise ValueError("TRACKING_CONFIGURATION_INVALID")
        self.enabled = enabled
        self.offline_verified = offline_verified

    @classmethod
    def from_settings(cls, settings):
        return cls(enabled=getattr(settings, "advanced_tracking_enabled", False),
                   offline_verified=getattr(settings, "advanced_offline_verified", False))

    def readiness(self):
        reason = ("TRACKING_DISABLED" if not self.enabled else
                  "TRACKING_OFFLINE_GUARD_REQUIRED" if not self.offline_verified else
                  "SCIPY_UNAVAILABLE" if not importlib.util.find_spec("scipy") else None)
        return {"available": reason is None, "provider": "bytetrack", "mode": "sampled_anonymous", "reason": reason}

    def analyze(self, landmarks, *, check=None):
        batch = LandmarkBatch.model_validate(landmarks.model_dump() if hasattr(landmarks, "model_dump") else landmarks)
        status = self.readiness()
        if not status["available"]:
            return TrackingReport(available=False, warnings=[status["reason"]])
        import numpy as np

        from workers.advanced.bytetrack.byte_tracker import BYTETracker

        args = SimpleNamespace(track_thresh=0.5, track_buffer=2, match_thresh=0.8, mot20=False)
        tracker, ids, samples, previous, previous_kind = BYTETracker(args), {}, [], None, None
        warnings = {"SAMPLED_TRACKS_NOT_IDENTITY_OR_CONTINUOUS_MOTION"}
        for sample in batch.samples:
            if check:
                check()
            # Prefer one body per subject; do not duplicate face/head/body regions.
            boxes = [box for box in sample.boxes if box.kind == "body"]
            if not boxes:
                boxes = [box for box in sample.boxes if box.kind == "face"]
            kind = boxes[0].kind if boxes else previous_kind
            if previous is not None and sample.time_us - previous > 1_000_000:
                tracker = BYTETracker(args)
                warnings.add("SPARSE_TIME_GAP_RESETS_ASSOCIATION")
            if previous_kind is not None and kind != previous_kind:
                tracker = BYTETracker(args)
                warnings.add("REGION_KIND_CHANGE_RESETS_ASSOCIATION")
            previous, previous_kind = sample.time_us, kind
            if any(box.confidence is None for box in boxes):
                warnings.add("MISSING_SCORE_USES_FIXED_ASSOCIATION_THRESHOLD")
            values = np.asarray([[box.x * 1000, box.y * 1000, (box.x + box.width) * 1000, (box.y + box.height) * 1000, box.confidence if box.confidence is not None else 0.6] for box in boxes[:8]], dtype=float).reshape(-1, 5)
            output = []
            for track in tracker.update(values, (1000, 1000), (1000, 1000)):
                # Predictions only support association; export matched observations.
                observed = track.observed_tlbr
                left, top, right, bottom = np.clip(observed / 1000, 0, 1)
                if right <= left or bottom <= top:
                    continue
                if track.track_id not in ids:
                    ids[track.track_id] = len(ids) + 1
                confidence = next(box.confidence for row, box in zip(values, boxes[:8], strict=True)
                                  if np.allclose(row[:4], observed, rtol=0, atol=1e-7)
                                  and abs(row[4] - track.score) < 1e-7)
                output.append(TrackedRegion(track_id=ids[track.track_id], x=float(left), y=float(top), width=float(right-left), height=float(bottom-top), score=confidence))
            samples.append(TrackingSample(time_us=sample.time_us, regions=output[:8]))
        return TrackingReport(available=True, samples=samples, warnings=sorted(warnings))
