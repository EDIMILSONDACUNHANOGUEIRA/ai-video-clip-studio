"""Private subprocess protocol: bounded JPEG input and subject-only JSON output."""

import base64
import json
import sys

from backend.schemas.landmarks import LandmarkBatch
from workers.ai_editor.landmarks import MAX_INPUT_BYTES, VisualLandmarkService


def main():
    payload = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(payload) > MAX_INPUT_BYTES:
        return 2
    try:
        data = json.loads(payload)
        if not isinstance(data, dict) or set(data) != {
            "configuration", "images", "times", "fallback_faces"
        }:
            return 2
        times, images, faces = data["times"], data["images"], data["fallback_faces"]
        if not isinstance(images, list) or not isinstance(times, list) or not isinstance(faces, list):
            return 2
        images = tuple(base64.b64decode(image, validate=True) for image in images)
        times = tuple(times)
        faces = tuple(tuple(items) for items in faces)
        # Validate the wire data using the parent method's guards, without
        # starting another child. Detector initialization remains lazy.
        validator = VisualLandmarkService(enabled=False)
        validator.analyze_samples(images, times, fallback_faces=faces)
        import cv2
        import numpy as np

        samples = []
        with VisualLandmarkService(**data["configuration"]) as service:
            for image, time_us, fallback in zip(images, times, faces, strict=True):
                bgr = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_COLOR)
                if bgr is None:
                    return 2
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                samples.append(service.analyze_rgb(rgb, time_us, fallback_faces=fallback))
        result = LandmarkBatch(samples=samples).model_dump_json().encode()
        from workers.ai_editor.landmarks import MAX_OUTPUT_BYTES

        if len(result) > MAX_OUTPUT_BYTES:
            return 2
        sys.stdout.buffer.write(result)
        sys.stdout.buffer.flush()
        return 0
    except Exception:
        # Native diagnostics / paths / private image data are never returned.
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
