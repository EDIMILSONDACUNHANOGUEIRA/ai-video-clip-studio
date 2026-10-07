"""Additive evidence, legacy serialization and the Director trust boundary."""
import json

import pytest
from pydantic import ValidationError
from test_ai_editor import FakeLLMProvider, context

from backend.schemas.editing import EditingOptions
from backend.schemas.semantic_visual import SemanticVisualSummary
from backend.schemas.understanding import VisualContext, VisualFrame
from workers.ai_editor.agents import DirectorAgent
from workers.ai_editor.understanding import VideoUnderstandingAgent


def frame_document():
    return dict(time_us=0, reasons=["coverage"], brightness=0.5,
                change_from_previous=None, faces=[], sha256="a" * 64)


def test_additive_fields_do_not_change_legacy_documents():
    old = frame_document()
    assert VisualFrame.model_validate(old).model_dump() == old
    visual = VisualContext(frames=[VisualFrame.model_validate(old)])
    assert "semantic" not in visual.model_dump()
    understanding = VideoUnderstandingAgent().analyze(context(), visual=visual)
    assert "semantic_catalog" not in understanding.model_dump()
    assert "subject_aware_layout" not in EditingOptions().model_dump()
    assert EditingOptions(subject_aware_layout=True).model_dump()["subject_aware_layout"] is True


def test_director_gets_geometry_and_similarity_without_weight_or_storage_identity():
    frame = frame_document()
    frame["landmarks"] = dict(time_us=0, provider="mediapipe_tasks", face_available=True,
        body_available=False, model_hashes={"face":"b" * 64}, boxes=[dict(
            kind="face", x=0.4, y=0.4, width=0.2, height=0.2, confidence=0.8)])
    visual = VisualContext.model_validate({"frames":[frame], "semantic":dict(
        available=True, model_sha256="c" * 64,
        samples=[dict(time_us=0, matches=[dict(topic="technology", cosine=0.31)])])})
    understanding = VideoUnderstandingAgent().analyze(context(), visual=visual)
    before = understanding.model_dump_json()
    fake = FakeLLMProvider()
    DirectorAgent(provider=fake, model="fake").direct(context(), understanding=understanding)
    wire = fake.requests[0]["understanding"]["visual"]
    assert wire["frames"][0]["landmarks"]["boxes"][0]["confidence"] == 0.8
    assert wire["semantic"]["samples"][0]["matches"][0]["cosine"] == 0.31
    assert "model_hashes" not in wire["frames"][0]["landmarks"]
    assert "model_sha256" not in wire["semantic"]
    assert "sha256" not in json.dumps(wire)
    assert understanding.model_dump_json() == before
    assert "embeddings" not in understanding.missing_signals
    assert {"speakers","objects","emotion"} <= set(understanding.missing_signals)


@pytest.mark.parametrize("score", [float("nan"), float("inf"), -1.1, 1.1])
def test_semantic_scores_are_finite_bounded_measurements(score):
    with pytest.raises(ValidationError):
        SemanticVisualSummary(available=True, model_sha256="c" * 64,
            samples=[dict(time_us=0,matches=[dict(topic="technology",cosine=score)])])


def test_evidence_must_refer_to_a_real_sample_and_same_timestamp():
    frame = frame_document()
    frame["landmarks"] = dict(time_us=1, provider="disabled")
    with pytest.raises(ValidationError):
        VisualFrame.model_validate(frame)
    with pytest.raises(ValidationError):
        VisualContext(frames=[VisualFrame.model_validate(frame_document())],
            semantic=SemanticVisualSummary(available=True,model_sha256="c"*64,
                samples=[dict(time_us=1,matches=[dict(topic="technology",cosine=0.2)])]))
