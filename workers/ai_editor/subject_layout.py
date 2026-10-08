"""Stable caption placement using sampled subject boxes and the effective crop.

There is no identity, product detection or OCR here. Sparse frame evidence and
estimated text extents remain explicit limitations in the decision report.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import Field, field_validator

from backend.schemas.editing import StrictModel, Time
from backend.schemas.landmarks import LandmarkRegion, LandmarkSample
from backend.schemas.understanding import VisualContext
from workers.captions.renderer import caption_style
from workers.reframing.tracking import normalize_crop


class ProjectedSubjectRegion(LandmarkRegion):
    time_us: Time


class LayoutDecision(StrictModel):
    version: Literal["subject-caption-layout-v1"] = "subject-caption-layout-v1"
    style: dict
    changed: bool
    reason: Literal[
        "manual_position_preserved",
        "no_subject_evidence",
        "original_position_clear",
        "sampled_safe_position",
        "no_safe_position",
        "crop_unresolved",
    ]
    warnings: list[str] = Field(default_factory=list, max_length=12)
    observed_regions: list[ProjectedSubjectRegion] = Field(default_factory=list, max_length=160)
    candidates_checked: int = Field(default=0, ge=0, le=8)
    estimated_caption_width: float = Field(ge=0, le=1)
    estimated_caption_height: float = Field(ge=0, le=1)

    @field_validator("style")
    @classmethod
    def bounded_style(cls, value):
        return caption_style(value)


def _center(points, relative_us):
    current = points[0]
    for following in points[1:]:
        if relative_us < following["time_us"]:
            if following["scene_reset"]:
                return current["x"], current["y"]
            fraction = max(0, min(1, (relative_us - current["time_us"]) / (
                following["time_us"] - current["time_us"]
            )))
            return tuple(
                current[axis] + (following[axis] - current[axis]) * fraction
                for axis in ("x", "y")
            )
        current = following
    return current["x"], current["y"]


def _project(region, time_us, crop, width, height, start_us, canvas=(1080, 1920)):
    out_width, out_height = canvas
    split = crop["mode"] == "split"
    half = out_height // 4 * 2
    if split:
        out_height = half
    if crop["mode"] in {"fit", "fit_blur"}:
        scale = min(out_width / width, out_height / height)
        display_width, display_height = width * scale, height * scale
        left, top = (out_width - display_width) / 2, (out_height - display_height) / 2
        x = (left + region.x * display_width) / out_width
        y = (top + region.y * display_height) / out_height
        w, h = region.width * display_width / out_width, region.height * display_height / out_height
    else:
        # Match the renderer's even-pixel crop, including zoom and edge clamp.
        crop_width = max(2, math.floor(min(width, height * out_width / out_height) / crop["zoom"] / 2) * 2)
        crop_height = max(2, math.floor(min(height, width * out_height / out_width) / crop["zoom"] / 2) * 2)
        center_x, center_y = _center(crop["keyframes"], time_us - start_us)
        left = max(0, min(width - crop_width, width * center_x - crop_width / 2))
        top = max(0, min(height - crop_height, height * center_y - crop_height / 2))
        x, y = (region.x * width - left) / crop_width, (region.y * height - top) / crop_height
        w, h = region.width * width / crop_width, region.height * height / crop_height
    right, bottom = min(1.0, x + w), min(1.0, y + h)
    x, y = max(0.0, x), max(0.0, y)
    if right <= x or bottom <= y:
        return None
    if split:
        y, bottom = y * half / canvas[1], bottom * half / canvas[1]
    return ProjectedSubjectRegion(
        time_us=time_us,
        kind=region.kind,
        confidence=region.confidence,
        x=x,
        y=y,
        width=right - x,
        height=bottom - y,
    )


def _overlap(rect, region):
    # Protection margin also covers small box / text-envelope estimation error.
    margin = 0.025 if region.kind in {"face", "head"} else 0.015
    left, top, right, bottom = rect
    return (
        left < region.x + region.width + margin
        and right > region.x - margin
        and top < region.y + region.height + margin
        and bottom > region.y - margin
    )


def _effective_crop(plan, duration_us):
    """Adapt the planner's resolved format without changing manual input grammar."""
    values = {key: value for key, value in plan.items() if key in {
        "mode", "zoom", "x", "y", "keyframes", "coordinates"
    }}
    split = values.get("mode") == "split"
    if split:
        values["mode"] = "track"
    if values.get("mode") in {"center", "fit", "fit_blur"} and values.get("keyframes"):
        points = values["keyframes"]
        if (
            not isinstance(points, list)
            or len(points) != 1
            or not isinstance(points[0], dict)
            or set(points[0]) - {"time_us", "x", "y", "scene_reset"}
            or type(points[0].get("time_us")) is not int
            or points[0]["time_us"] != 0
            or points[0].get("scene_reset", False) is not False
        ):
            raise ValueError("Invalid resolved static crop")
        point = points[0]
        values.pop("keyframes")
        values.update(x=point.get("x"), y=point.get("y"))
    result = normalize_crop(values, duration_us)
    return {**result, "mode": "split"} if split else result


class SubjectAwareLayoutAgent:
    SAFE_MARGIN = 0.06

    def configure(
        self,
        style,
        visual,
        crop_plan,
        source_width,
        source_height,
        start_us,
        end_us,
        *,
        manual_position=False,
        canvas=(1080, 1920),
    ):
        options = caption_style(style)
        from backend.schemas.output import validate_canvas

        canvas = validate_canvas(canvas)
        if (
            type(manual_position) is not bool
            or type(start_us) is not int
            or type(end_us) is not int
            or not 0 <= start_us < end_us <= 14_400_000_000
            or not end_us - start_us <= 300_000_000
            or type(source_width) not in (int, float)
            or type(source_height) not in (int, float)
            or not math.isfinite(source_width)
            or not math.isfinite(source_height)
            or not 2 <= source_width <= 16384
            or not 2 <= source_height <= 16384
        ):
            raise ValueError("Invalid subject layout geometry")
        # This is a conservative display envelope, not font rasterization or an
        # assertion that every transcript line fits. Two lines are budgeted.
        text_width = 0.84
        text_height = min(
            0.35,
            max(0.12, 2 * (options["font_size"] + 2 * options["outline"] + options["shadow"])
                * 1.35 / canvas[1]),
        )
        base = {
            "style": options,
            "changed": False,
            "estimated_caption_width": text_width,
            "estimated_caption_height": text_height,
        }
        if manual_position or options["x"] != 0.5 or options["y"] != 0.82:
            return LayoutDecision(**base, reason="manual_position_preserved")
        visual = VisualContext.model_validate(
            visual.model_dump() if hasattr(visual, "model_dump") else visual
        )
        if any(not start_us <= frame.time_us < end_us for frame in visual.frames):
            raise ValueError("Subject evidence lies outside layout interval")
        if not isinstance(crop_plan, dict) or crop_plan.get("mode") == "auto":
            return LayoutDecision(
                **base, reason="crop_unresolved", warnings=["SUBJECT_LAYOUT_CROP_UNRESOLVED"]
            )
        crop = _effective_crop(crop_plan, end_us - start_us)
        observed, outside = [], False
        for frame in visual.frames:
            sample = getattr(frame, "landmarks", None)
            regions = []
            if sample is not None:
                sample = LandmarkSample.model_validate(sample.model_dump())
                if sample.time_us != frame.time_us:
                    raise ValueError("Subject evidence timestamp changed")
                regions.extend(sample.boxes)
            # Preserve the verified existing Haar observations if the optional
            # provider is absent or reports no usable face/head box.
            if not any(region.kind in {"face", "head"} for region in regions):
                regions.extend(
                    LandmarkRegion(kind="face", **face.model_dump()) for face in frame.faces[:8]
                )
            for region in regions:
                projected = _project(
                    region, frame.time_us, crop, source_width, source_height, start_us, canvas
                )
                if projected is None:
                    outside = True
                else:
                    observed.append(projected)
                if crop["mode"] == "split":
                    half = canvas[1] // 4 * 2
                    lower = _project(region, frame.time_us, {**crop, "mode": "fit"},
                                     source_width, source_height, start_us, (canvas[0], canvas[1] - half))
                    if lower is not None:
                        observed.append(lower.model_copy(update={
                            "y": half / canvas[1] + lower.y * (canvas[1] - half) / canvas[1],
                            "height": lower.height * (canvas[1] - half) / canvas[1],
                        }))
        warnings = ["SUBJECT_LAYOUT_SPARSE_EVIDENCE", "CAPTION_LAYOUT_ESTIMATED_BOUNDS"]
        if outside:
            warnings.append("SUBJECT_LAYOUT_REGION_OUTSIDE_CROP")
        if not observed:
            return LayoutDecision(**base, reason="no_subject_evidence", warnings=warnings)
        checked = 0
        for y in (options["y"], 0.70, 0.50, 0.30, 0.20):
            checked += 1
            rect = (0.5 - text_width / 2, y - text_height / 2,
                    0.5 + text_width / 2, y + text_height / 2)
            if (
                rect[0] < self.SAFE_MARGIN
                or rect[1] < self.SAFE_MARGIN
                or rect[2] > 1 - self.SAFE_MARGIN
                or rect[3] > 1 - self.SAFE_MARGIN
                or any(_overlap(rect, region) for region in observed)
            ):
                continue
            changed = y != options["y"]
            return LayoutDecision(
                **{**base, "style": {**options, "y": y}, "changed": changed},
                reason="sampled_safe_position" if changed else "original_position_clear",
                warnings=warnings,
                observed_regions=observed,
                candidates_checked=checked,
            )
        return LayoutDecision(
            **base,
            reason="no_safe_position",
            warnings=[*warnings, "SUBJECT_LAYOUT_NO_SAFE_POSITION"],
            observed_regions=observed,
            candidates_checked=checked,
        )
