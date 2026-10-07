"""Native OTIO exchange with bounded data and no adapters/media-linker execution.

Canonical microseconds remain exact integers in namespaced metadata. RationalTime
also retains fractional frames; interchange does not round 29.97 to 30 fps.
FFmpeg source/output EDL is consumed read-only, and imported files are validated
proposals only. Unknown effects or new media paths never become render commands.
"""
from __future__ import annotations

import json
import math
from fractions import Fraction
from uuid import UUID

from backend.schemas.advanced_timeline import CanonicalTimeline
from backend.schemas.api import RevisionDocument

MAX_BYTES = 2_000_000
NAMESPACE = "clip_studio"
_SCHEMAS = {"Timeline.1", "Stack.1", "Track.1", "Clip.2", "Clip.1", "ExternalReference.1", "RationalTime.1", "TimeRange.1"}


class TimelineUnavailable(RuntimeError):
    pass


def _bindings():
    from backend.core.flags import env_enabled

    if not env_enabled("STUDIO_OTIO_ENABLED"):
        raise TimelineUnavailable("OTIO_DISABLED")
    try:
        import opentimelineio as otio
    except ImportError:
        raise TimelineUnavailable("OTIO_UNAVAILABLE") from None
    return otio


def canonical_from_edl(*, video_id: UUID, clip_id: UUID, revision: int, source_duration_us: int, edl: dict, fps_numerator=30, fps_denominator=1, warnings=()) -> CanonicalTimeline:
    if not isinstance(edl, dict) or edl.get("version") != "edl-v1":
        raise ValueError("TIMELINE_EDL_VERSION_INVALID")
    if set(edl) != {"version", "source_start_us", "source_end_us", "output_duration_us", "intervals"}:
        raise ValueError("TIMELINE_EDL_FIELDS_INVALID")
    result = CanonicalTimeline(
        video_id=video_id, clip_id=clip_id, revision=revision,
        source_duration_us=source_duration_us, fps_numerator=fps_numerator,
        fps_denominator=fps_denominator, output_duration_us=edl["output_duration_us"],
        spans=edl["intervals"], warnings=list(warnings),
    )
    start, end = edl["source_start_us"], edl["source_end_us"]
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= source_duration_us:
        raise ValueError("TIMELINE_EDL_WINDOW_INVALID")
    if result.spans[0].source_start_us < start or result.spans[-1].source_end_us > end:
        raise ValueError("TIMELINE_EDL_WINDOW_MISMATCH")
    return result


def _safe_editorial_metadata(document: dict | None) -> dict:
    if document is None:
        return {}
    # Existing revision validation reuses bounded caption/crop/audio rules. Only
    # explicit allowlisted fields leave this module, never __ai_edit raw payloads.
    fields = set(RevisionDocument.model_fields) - {"expected_revision"}
    safe = {key: value for key, value in document.items() if key in fields}
    validated = RevisionDocument.model_validate({"expected_revision": 1, **safe})
    return validated.model_dump(mode="json", exclude={"expected_revision"})


def export_otio(timeline: CanonicalTimeline, document: dict | None = None) -> str:
    otio = _bindings()
    timeline = CanonicalTimeline.model_validate(timeline)
    fps = float(Fraction(timeline.fps_numerator, timeline.fps_denominator))
    rt = otio.opentime.RationalTime
    tr = otio.opentime.TimeRange
    native = otio.schema.Timeline(name=f"clip-{timeline.clip_id}-r{timeline.revision}")
    native.global_start_time = rt(0, fps)
    payload = timeline.model_dump(mode="json", exclude={"spans"})
    payload["editorial"] = _safe_editorial_metadata(document)
    payload["metadata_only_features"] = ["captions", "crop", "audio_mix", "creative_effects"]
    payload["media_relink_required"] = True
    native.metadata[NAMESPACE] = payload
    track = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    native.tracks.append(track)
    for index, span in enumerate(timeline.spans):
        clip = otio.schema.Clip(name=f"source-{index + 1}")
        clip.media_reference = otio.schema.ExternalReference(
            target_url=f"studio-media/{timeline.video_id}",
            available_range=tr(rt(0, fps), rt(timeline.source_duration_us * fps / 1_000_000, fps)),
        )
        clip.source_range = tr(
            rt(span.source_start_us * fps / 1_000_000, fps),
            rt((span.source_end_us - span.source_start_us) * fps / 1_000_000, fps),
        )
        clip.metadata[NAMESPACE] = span.model_dump()
        track.append(clip)
    content = otio.core.serialize_json_to_string(native, indent=2)
    if len(content.encode("utf-8")) > MAX_BYTES:
        raise ValueError("TIMELINE_EXPORT_LIMIT")
    return content


def _bounded_json(content: str) -> dict:
    if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_BYTES:
        raise ValueError("TIMELINE_IMPORT_LIMIT")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("TIMELINE_DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    try:
        value = json.loads(content, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("TIMELINE_NONFINITE_JSON")))
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("TIMELINE_JSON_INVALID") from None
    nodes = 0
    def walk(item, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > 20_000 or depth > 16:
            raise ValueError("TIMELINE_STRUCTURE_LIMIT")
        if isinstance(item, dict):
            schema = item.get("OTIO_SCHEMA")
            if schema is not None and schema not in _SCHEMAS:
                raise ValueError("TIMELINE_SCHEMA_UNSUPPORTED")
            for key, child in item.items():
                if len(key) > 100:
                    raise ValueError("TIMELINE_KEY_LIMIT")
                walk(child, depth + 1)
        elif isinstance(item, list):
            if len(item) > 2000:
                raise ValueError("TIMELINE_LIST_LIMIT")
            for child in item:
                walk(child, depth + 1)
        elif isinstance(item, str) and len(item) > 16_000:
            raise ValueError("TIMELINE_STRING_LIMIT")
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("TIMELINE_NUMBER_INVALID")
    walk(value)
    if not isinstance(value, dict) or value.get("OTIO_SCHEMA") != "Timeline.1":
        raise ValueError("TIMELINE_TOP_LEVEL_INVALID")
    return value


def _time_matches(time, expected_us, fps):
    if time is None or not math.isfinite(time.value) or not math.isclose(time.rate, fps, rel_tol=1e-12):
        return False
    return abs(time.to_seconds() * 1_000_000 - expected_us) <= 0.5


def validate_otio(content: str, *, video_id: UUID, clip_id: UUID, source_duration_us: int) -> CanonicalTimeline:
    raw = _bounded_json(content)
    def owned_targets(node):
        if isinstance(node, dict):
            if "target_url" in node and node["target_url"] != f"studio-media/{video_id}":
                raise ValueError("TIMELINE_MEDIA_OUTSIDE_PROJECT")
            for value in node.values():
                owned_targets(value)
        elif isinstance(node, list):
            for value in node:
                owned_targets(value)
    owned_targets(raw)
    metadata = raw.get("metadata", {})
    if not isinstance(metadata, dict) or set(metadata) != {NAMESPACE}:
        raise ValueError("TIMELINE_METADATA_UNSUPPORTED")
    payload = metadata[NAMESPACE]
    if not isinstance(payload, dict):
        raise ValueError("TIMELINE_METADATA_INVALID")
    allowed = (set(CanonicalTimeline.model_fields) - {"spans"}) | {"editorial", "metadata_only_features", "media_relink_required"}
    if set(payload) != allowed or payload["media_relink_required"] is not True:
        raise ValueError("TIMELINE_METADATA_INVALID")
    editorial = payload["editorial"]
    if not isinstance(editorial, dict) or set(editorial) - (set(RevisionDocument.model_fields) - {"expected_revision"}):
        raise ValueError("TIMELINE_EDITORIAL_FIELDS_UNSUPPORTED")
    _safe_editorial_metadata(payload["editorial"] or None)
    if payload["metadata_only_features"] != ["captions", "crop", "audio_mix", "creative_effects"]:
        raise ValueError("TIMELINE_EFFECTS_UNSUPPORTED")
    # Core deserializer only: does not discover adapters, run hooks, or relink media.
    otio = _bindings()
    try:
        native = otio.core.deserialize_json_from_string(content)
    except Exception:
        raise ValueError("TIMELINE_NATIVE_INVALID") from None
    if len(native.tracks) != 1 or native.tracks[0].kind != otio.schema.TrackKind.Video:
        raise ValueError("TIMELINE_TRACK_UNSUPPORTED")
    track = native.tracks[0]
    if track.effects or track.source_range is not None or track.markers or native.tracks.effects or native.tracks.source_range is not None or native.tracks.markers:
        raise ValueError("TIMELINE_COMPOSITION_UNSUPPORTED")
    if not 1 <= len(track) <= 64:
        raise ValueError("TIMELINE_CLIP_LIMIT")
    spans = []
    for item in track:
        if not isinstance(item, otio.schema.Clip) or item.effects or item.markers or not item.enabled:
            raise ValueError("TIMELINE_ITEM_UNSUPPORTED")
        if not isinstance(item.media_reference, otio.schema.ExternalReference) or item.media_reference.target_url != f"studio-media/{video_id}" or item.media_reference.metadata or item.media_reference.available_image_bounds is not None:
            raise ValueError("TIMELINE_MEDIA_OUTSIDE_PROJECT")
        if set(item.metadata) != {NAMESPACE}:
            raise ValueError("TIMELINE_ITEM_METADATA_UNSUPPORTED")
        spans.append(dict(item.metadata[NAMESPACE]))
    values = {key: value for key, value in payload.items() if key in CanonicalTimeline.model_fields}
    result = CanonicalTimeline.model_validate_json(json.dumps({**values, "spans": spans}))
    if result.video_id != video_id or result.clip_id != clip_id or result.source_duration_us != source_duration_us:
        raise ValueError("TIMELINE_PROJECT_MISMATCH")
    fps = result.fps_numerator / result.fps_denominator
    if not _time_matches(native.global_start_time, 0, fps):
        raise ValueError("TIMELINE_START_MISMATCH")
    for item, span in zip(track, result.spans, strict=True):
        if item.source_range is None or not _time_matches(item.source_range.start_time, span.source_start_us, fps) or not _time_matches(item.source_range.duration, span.source_end_us - span.source_start_us, fps):
            raise ValueError("TIMELINE_NATIVE_TIME_MISMATCH")
        available = item.media_reference.available_range
        if available is None or not _time_matches(available.start_time, 0, fps) or not _time_matches(available.duration, source_duration_us, fps):
            raise ValueError("TIMELINE_AVAILABLE_RANGE_MISMATCH")
    if not _time_matches(native.duration(), result.output_duration_us, fps):
        raise ValueError("TIMELINE_NATIVE_DURATION_MISMATCH")
    return result


def timeline_runtime_status() -> dict:
    try:
        otio = _bindings()
        return {"available": True, "provider": "opentimelineio", "version": otio.__version__, "format": "otio_json", "import_mutation": False, "adapters_enabled": False}
    except TimelineUnavailable as error:
        return {"available": False, "provider": "opentimelineio", "reason": str(error)}
