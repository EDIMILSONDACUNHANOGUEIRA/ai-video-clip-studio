"""Contract/security tests independent of optional C++ bindings."""
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.color import ColorPreviewRequest, ColorProfile
from workers.advanced.timeline import _bounded_json, canonical_from_edl


def edl():
    return {"version": "edl-v1", "source_start_us": 1_000_001, "source_end_us": 8_000_002,
            "output_duration_us": 5_000_001, "intervals": [
                {"source_start_us": 1_000_001, "source_end_us": 3_000_001, "output_start_us": 0, "output_end_us": 2_000_000},
                {"source_start_us": 5_000_001, "source_end_us": 8_000_002, "output_start_us": 2_000_000, "output_end_us": 5_000_001}]}


def canonical(document=None):
    return canonical_from_edl(video_id=uuid4(), clip_id=uuid4(), revision=7,
                              source_duration_us=90_000_000, edl=document or edl(),
                              fps_numerator=30000, fps_denominator=1001)


def test_exact_edl_microseconds_and_2997_preserved_without_mutation():
    original = edl()
    saved = json.dumps(original, sort_keys=True)
    value = canonical(original)
    assert value.fps_numerator == 30000 and value.fps_denominator == 1001
    assert value.spans[1].source_end_us == 8_000_002
    assert value.output_duration_us == 5_000_001
    assert json.dumps(original, sort_keys=True) == saved


@pytest.mark.parametrize("change", [
    lambda doc: doc.update(version="future"),
    lambda doc: doc.update(source_end_us=7_000_000),
    lambda doc: doc.update(output_duration_us=True),
    lambda doc: doc.update(extra="file:///etc/passwd"),
    lambda doc: doc["intervals"][1].update(output_start_us=2_000_001),
    lambda doc: doc["intervals"][1].update(source_start_us=2_500_000),
])
def test_unsafe_edl_rejected(change):
    value = edl()
    change(value)
    with pytest.raises((ValueError, ValidationError)):
        canonical(value)


@pytest.mark.parametrize("content", [
    '{"OTIO_SCHEMA":"Timeline.1","metadata":{"a":1,"a":2}}',
    '{"OTIO_SCHEMA":"Timeline.1","value":NaN}',
    '{"OTIO_SCHEMA":"SerializableCollection.1"}',
    '{"OTIO_SCHEMA":"Timeline.1","children":[{"OTIO_SCHEMA":"Effect.1"}]}',
    '{"OTIO_SCHEMA":"Timeline.1","value":"' + "x" * 16_001 + '"}',
    "[" * 20 + "1" + "]" * 20,
    "x" * 2_000_001,
], ids=["duplicate", "nonfinite", "top-level", "effects", "string-limit", "depth-limit", "byte-limit"])
def test_noncanonical_or_unbounded_json_rejected_before_native_parser(content):
    with pytest.raises(ValueError):
        _bounded_json(content)


@pytest.mark.parametrize("options", [
    {"preset": "file:///tmp/malicious.cube"},
    {"input_space": "hdr_pq"},
    {"exposure_stops": float("nan")},
    {"exposure_stops": 1.01},
    {"saturation": 1.51},
    {"config": "private.ocio"},
])
def test_color_request_excludes_unbounded_controls_external_config_and_unknown_space(options):
    with pytest.raises(ValidationError):
        ColorProfile.model_validate(options)


def test_color_pixels_are_bounded_json_lists():
    assert ColorPreviewRequest.model_validate({"pixels": [[0.0, 0.5, 1.0]]}).pixels == [[0.0, 0.5, 1.0]]
    for pixels in ([[0.0, 0.5]], [[-0.1, 0.5, 1.0]], [[0.0, 0.5, 1.0]] * 65):
        with pytest.raises(ValidationError):
            ColorPreviewRequest.model_validate({"pixels": pixels})
