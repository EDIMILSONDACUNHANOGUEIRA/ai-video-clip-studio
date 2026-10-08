from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.api import ProcessingCreate, RevisionDocument
from backend.schemas.output import OUTPUT_SIZES, output_size
from workers.tasks.editorial import initial_document


def test_default_configuration_and_revision_keep_legacy_shape():
    body = ProcessingCreate(video_id=uuid4(), pipeline="clips", output_format="9:16")
    assert "output_format" not in body.model_dump() and "crop_mode" not in body.model_dump()
    document = RevisionDocument(expected_revision=1, start_us=0, end_us=20_000_000)
    assert "output_format" not in document.model_dump()
    assert "output_format" not in initial_document({"start_us":0,"end_us":20_000_000}, {})


@pytest.mark.parametrize("format", list(OUTPUT_SIZES))
def test_output_choice_survives_revision_serialization(format):
    body = RevisionDocument(expected_revision=1, start_us=0, end_us=20_000_000,
                            output_format=format, crop_mode="fit_blur")
    assert body.model_dump().get("output_format", "9:16") == format
    assert output_size(format) == OUTPUT_SIZES[format]


@pytest.mark.parametrize("value", ["2:3", "1080:1920;movie=http://example.invalid", True, []])
def test_output_format_rejects_arbitrary_dimensions_and_filter_code(value):
    with pytest.raises((ValueError, ValidationError)):
        output_size(value)
    with pytest.raises(ValidationError):
        ProcessingCreate(video_id=uuid4(), pipeline="clips", output_format=value)
