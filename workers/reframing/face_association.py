"""Anonymous face association; only matched detections steer the crop."""

from types import SimpleNamespace

from workers.reframing.tracking import HOLD_US


class FaceAssociation:
    def __init__(self, initial_box=None):
        self.target = None
        self.last_seen = None
        self.tracker = None
        self.available = True
        self.initial_box = initial_box

    def reset(self):
        self.target = self.last_seen = None
        try:
            from workers.advanced.bytetrack.byte_tracker import BYTETracker

            self.tracker = BYTETracker(
                SimpleNamespace(track_thresh=0.5, track_buffer=8, match_thresh=0.85, mot20=True)
            )
        except ImportError:
            self.available = False
            self.tracker = None

    def choose(self, boxes, time_us, previous_xy, *, scene_reset=False):
        import numpy as np

        if self.tracker is None or scene_reset:
            self.reset()

        def preferred(values):
            if self.target is None and self.initial_box is not None:
                box, self.initial_box = self.initial_box, None
                return (
                    min(values, key=lambda b: sum((b[i] - box[i]) ** 2 for i in range(4)))
                    if values
                    else None
                )
            return (
                max(
                    values,
                    key=lambda b: (
                        (b[2] - b[0])
                        * (b[3] - b[1])
                        / (1 + 4 * ((b[0] + b[2]) / 2 - previous_xy[0]) ** 2)
                    ),
                )
                if values
                else None
            )

        if not self.available:
            return preferred(boxes)
        values = np.asarray(
            [[b[0] * 1000, b[1] * 1000, b[2] * 1000, b[3] * 1000, b[4]] for b in boxes[:20]],
            dtype=float,
        ).reshape(-1, 5)
        tracks = self.tracker.update(values, (1000, 1000), (1000, 1000))
        selected = next((track for track in tracks if track.track_id == self.target), None)
        if (
            selected is None
            and self.target is not None
            and self.last_seen is not None
            and time_us - self.last_seen <= HOLD_US
        ):
            return None
        if selected is None and tracks:
            preferred_box = preferred(
                [(*tuple(track.observed_tlbr / 1000), track.score) for track in tracks]
            )
            selected = next(
                track
                for track in tracks
                if np.allclose(track.observed_tlbr / 1000, preferred_box[:4])
            )
        if selected is None:
            return None
        self.target, self.last_seen = selected.track_id, time_us
        return (
            *tuple(float(value) for value in selected.observed_tlbr / 1000),
            float(selected.score),
        )


def stable_initial_face(batches):
    """Prefer a repeatedly detected initial face over a one-frame false positive."""
    if not batches or not batches[0]:
        return None

    def evidence(box):
        repeats = 0
        previous = box
        for boxes in batches[1:3]:
            nearest = (
                min(boxes, key=lambda b: sum((b[i] - previous[i]) ** 2 for i in range(4)))
                if boxes
                else None
            )
            if nearest is None:
                continue
            area = (previous[2] - previous[0]) * (previous[3] - previous[1])
            other = (nearest[2] - nearest[0]) * (nearest[3] - nearest[1])
            displacement = ((nearest[0] + nearest[2] - previous[0] - previous[2]) / 2) ** 2 + (
                (nearest[1] + nearest[3] - previous[1] - previous[3]) / 2
            ) ** 2
            if 0.5 * area <= other <= 2 * area and displacement <= 0.10**2:
                repeats += 1
                previous = nearest
        return repeats, (box[2] - box[0]) * (box[3] - box[1])

    return max(batches[0], key=evidence)


def detect_modern_batches(service, samples, *, check):
    """Bounded batches reuse the existing isolated inference protocol (eight frames)."""
    if service is None:
        return {}
    from backend.schemas.understanding import FaceBox

    result = {}
    for start in range(0, len(samples), 8):
        batch = samples[start : start + 8]
        check()
        measured = service.analyze_samples(
            tuple(item["jpeg"] for item in batch),
            tuple(item["time_us"] for item in batch),
            check=check,
            fallback_faces=tuple(
                tuple(
                    FaceBox(x=b[0], y=b[1], width=b[2] - b[0], height=b[3] - b[1])
                    for b in item["faces"][:8]
                )
                for item in batch
            ),
        )
        for sample in measured:
            if sample.provider == "mediapipe_tasks" and sample.face_available:
                result[sample.time_us] = [
                    (box.x, box.y, box.x + box.width, box.y + box.height, box.confidence or 0.6)
                    for box in sample.boxes
                    if box.kind == "face"
                ]
        check()
    return result
