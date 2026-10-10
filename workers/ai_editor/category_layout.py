"""Opt-in anonymous layouts. Corner rectangles are hypotheses; HUD is contained in full."""

import io

from backend.schemas.moments import MomentLayout, ViewportRegion


def _region(face):
    width, height = min(1.0, face.width * 2.6), min(1.0, face.height * 3.0)
    x = max(0.0, min(1 - width, face.x + face.width / 2 - width / 2))
    y = max(0.0, min(1 - height, face.y + face.height / 2 - height / 2))
    return ViewportRegion(x=float(x), y=float(y), width=float(width), height=float(height))


def detect_category_layout(
    category, options, visual, *, images=(), manual_crop="auto", crop_locked=False
):
    if not options.category_layout or crop_locked or manual_crop not in {"auto", "split"}:
        return None, {
            "applied": False,
            "code": "MANUAL_CROP_OR_LOCK_PRESERVED"
            if crop_locked or manual_crop not in {"auto", "split"}
            else "NOT_REQUESTED",
        }
    frames = list(visual.frames) if visual is not None else []
    if category == "gameplay":
        try:
            import cv2
            import numpy as np
            from PIL import Image

            candidates = []
            for index, frame in enumerate(frames):
                if index >= len(images):
                    break
                with Image.open(io.BytesIO(images[index])) as picture:
                    gray = cv2.cvtColor(np.asarray(picture.convert("RGB")), cv2.COLOR_RGB2GRAY)
                height, width = gray.shape
                edges = cv2.Canny(gray, 60, 160)
                contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
                for contour in contours:
                    perimeter = cv2.arcLength(contour, True)
                    polygon = cv2.approxPolyDP(contour, 0.025 * perimeter, True)
                    if len(polygon) != 4 or not cv2.isContourConvex(polygon):
                        continue
                    x, y, w, h = cv2.boundingRect(polygon)
                    rectangle = (x / width, y / height, w / width, h / height)
                    rx, ry, rw, rh = rectangle
                    if (
                        not 0.08 <= rw <= 0.42
                        or not 0.08 <= rh <= 0.48
                        or not 0.6 <= rw / rh <= 2.2
                    ):
                        continue
                    if not (rx < 0.15 or rx + rw > 0.85) or not (ry < 0.2 or ry + rh > 0.8):
                        continue
                    if any(
                        rx <= face.x + face.width / 2 <= rx + rw
                        and ry <= face.y + face.height / 2 <= ry + rh
                        for face in frame.faces
                    ):
                        candidates.append((index, rectangle))
            for _, candidate in candidates:
                support = len(
                    {
                        frame_index
                        for frame_index, other in candidates
                        if max(abs(a - b) for a, b in zip(candidate, other, strict=True)) < 0.06
                    }
                )
                if support >= 2:
                    x, y, w, h = candidate
                    region = ViewportRegion(
                        x=float(x),
                        y=float(y),
                        width=float(min(w, 1 - x)),
                        height=float(min(h, 1 - y)),
                    )
                    layout = MomentLayout(
                        mode="webcam_split",
                        regions=[region],
                        confidence=0.65,
                        provider="face_rectangle_heuristic",
                        hud_protection="full_frame_contain",
                        warnings=[
                            "WEBCAM_RECTANGLE_IS_SAMPLED_HEURISTIC",
                            "HUD_PROTECTED_BY_FULL_FRAME_CONTAIN_NOT_HUD_RECOGNITION",
                        ],
                    )
                    return layout, {"applied": True, **layout.model_dump(mode="json")}
        except (ImportError, ValueError, OSError, RuntimeError):
            pass
        # The bottom keeps the complete source; the established face tracker drives the top.
        return None, {
            "applied": False,
            "code": "WEBCAM_RECTANGLE_UNAVAILABLE_EXISTING_SPLIT_OR_MANUAL_CROP_PRESERVED",
            "hud_protection": "full_frame_contain" if manual_crop == "split" else "not_applied",
        }
    if category in {"podcast", "interview"}:
        if options.stacked_people:
            frame = next((sample for sample in frames if len(sample.faces) >= 2), None)
            if frame:
                faces = sorted(
                    sorted(frame.faces, key=lambda face: face.width * face.height, reverse=True)[
                        :2
                    ],
                    key=lambda face: face.x,
                )
                layout = MomentLayout(
                    mode="people_stacked",
                    regions=[_region(face) for face in faces],
                    confidence=0.6,
                    provider="anonymous_face_samples",
                    warnings=[
                        "SAMPLED_PEOPLE_LAYOUT_NOT_ACTIVE_SPEAKER_IDENTIFICATION",
                        "STATIC_REGIONS_REQUIRE_VISUAL_REVIEW",
                    ],
                )
                return layout, {"applied": True, **layout.model_dump(mode="json")}
        layout = MomentLayout(
            mode="face_hold",
            confidence=0.5,
            provider="existing_face_hold",
            warnings=[
                "FACE_HOLD_IS_NOT_VERIFIED_ACTIVE_SPEAKER",
                "PYANNOTE_FACE_VOICE_ASSOCIATION_UNAVAILABLE",
            ],
        )
        return layout, {"applied": True, **layout.model_dump(mode="json")}
    return None, {"applied": False, "code": "CATEGORY_LAYOUT_NOT_CONFIGURED"}
