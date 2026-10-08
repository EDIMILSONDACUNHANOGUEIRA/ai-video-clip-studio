import copy
import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from backend.schemas.api import ProcessingCreate
from workers.llm.providers import LLMError, OllamaProvider
from workers.scoring.control import AnalysisError, Budget
from workers.scoring.producer import ProducedEvaluation, produce_clips, topic_blocks


def transcript(count=3, aligned=True):
    return {"segments": [
        {"start_us": i * 20_000_000, "end_us": (i + 1) * 20_000_000,
         "text": f"Tema{i} começo meio conclusão.", "words": [
             {"start_us": i * 20_000_000 + j * 5_000_000,
              "end_us": i * 20_000_000 + (j + 1) * 5_000_000,
              "text": word} for j, word in enumerate([f"Tema{i}", "começo", "meio", "conclusão."])
         ] if aligned else []}
        for i in range(count)]}


def response(request, topic="Aprendizado", value=0.8):
    return {"candidate_id": request["candidate_id"], "topic": topic,
            "rubric": {key: value for key in ProducedEvaluation.model_fields["rubric"].annotation.model_fields} |
                      {"hook_first_3s": value if request["first_3s_text"] is not None else None},
            "reason": "Trecho com começo e conclusão próprios.", "title": "Uma ideia prática",
            "hook": "Aprenda com um exemplo.", "hashtags": ["#Aprendizado"]}


class FixtureOllama(OllamaProvider):
    def __init__(self, modifier=None):
        super().__init__("http://127.0.0.1:11434")
        self.calls = []
        self.modifier = modifier

    def generate_structured_output(self, request, **kwargs):
        self.calls.append(copy.deepcopy(request))
        value = response(request, topic=f"Tema {len(self.calls) % 2}")
        return self.modifier(value, len(self.calls)) if self.modifier else value


def baseline():
    return {"candidates": [{"id": "old", "start_us": 0, "end_us": 20_000_000,
                            "score": 70, "selected": True}], "scenes": [], "llm": {"applied": False}}


def test_topics_cover_every_unit_beyond_128_anchors():
    document = transcript(300)
    blocks = topic_blocks(document, duration_us=6_000_000_000, preset="auto", budget=Budget.start())
    assert sum(len(block) for block in blocks) == 1200
    assert blocks[0][0].start == 0 and blocks[-1][-1].end == 6_000_000_000
    assert [unit.text for block in blocks for unit in block] == [
        word["text"] for segment in document["segments"] for word in segment["words"]]


def test_success_scores_new_candidates_and_prioritizes_distinct_topics_without_overlap():
    before = baseline()
    provider = FixtureOllama()
    audio = [{"start_us": 0, "end_us": 60_000_000, "rms": .05, "saturation": 0, "silence": False}]
    result = produce_clips(before, transcript(), duration_us=60_000_000, preset="15_30",
                           provider=provider, model="fixture", audio_bins=audio, max_clips=2)
    assert result["producer"]["status"] == "APPLIED"
    selected = [item for item in result["candidates"] if item["selected"]]
    assert len(selected) == 2 and len({item["producer"]["topic"] for item in selected}) == 2
    assert all(item["metrics"]["audio"] == 1.0 for item in result["candidates"])
    assert selected[0]["end_us"] <= selected[1]["start_us"]
    assert before == baseline()
    assert all(call["first_3s_text"] is not None for call in provider.calls)


@pytest.mark.parametrize("kind", ["failure", "wrong_id", "invalid_score", "invented_hook"])
def test_invalid_or_failed_late_response_restores_baseline_atomically(kind):
    def modify(value, number):
        if number == 2:
            if kind == "failure":
                raise LLMError("LLM_TIMEOUT")
            if kind == "wrong_id":
                value["candidate_id"] = "not-given"
            elif kind == "invalid_score":
                value["rubric"]["retention_potential"] = float("nan")
            elif kind == "invented_hook":
                value["rubric"]["hook_first_3s"] = .8
        return value
    before = baseline()
    result = produce_clips(before, transcript(aligned=kind != "invented_hook"),
                           duration_us=60_000_000, preset="15_30", provider=FixtureOllama(modify), model="fixture")
    assert result.pop("producer")["status"] == "FALLBACK"
    assert result == before == baseline()


def test_unavailable_ollama_preserves_all_baseline_fields():
    before = baseline()
    result = produce_clips(before, transcript(), duration_us=60_000_000)
    assert result.pop("producer")["code"] == "PRODUCER_LOCAL_OLLAMA_UNAVAILABLE"
    assert result == before


def test_missing_word_times_never_invent_opening_evidence_or_partial_boundaries():
    provider = FixtureOllama()
    result = produce_clips(baseline(), transcript(aligned=False), duration_us=60_000_000,
                           preset="15_30", provider=provider, model="fixture")
    assert result["producer"]["status"] == "APPLIED"
    assert all(call["first_3s_text"] is None for call in provider.calls)
    assert [(item["start_us"], item["end_us"]) for item in result["candidates"]] == [
        (0, 20_000_000), (20_000_000, 40_000_000), (40_000_000, 60_000_000)]


def test_cancelled_work_propagates_cancellation_instead_of_resuming_rendering():
    with pytest.raises(AnalysisError, match="analisar"):
        produce_clips(baseline(), transcript(), duration_us=60_000_000, provider=FixtureOllama(),
                      model="fixture", cancelled=lambda: True)


def test_default_processing_payload_remains_identical_and_option_is_strict():
    identifier = uuid4()
    value = ProcessingCreate(video_id=identifier, pipeline="clips")
    assert "clip_producer" not in value.model_dump()
    assert ProcessingCreate(video_id=identifier, pipeline="clips", clip_producer=True).model_dump()["clip_producer"] is True
    with pytest.raises(ValidationError):
        ProcessingCreate(video_id=identifier, pipeline="clips", clip_producer="yes")
    with pytest.raises(ValidationError):
        ProcessingCreate(video_id=identifier, clip_producer=True)


def test_ollama_protocol_uses_producer_prompt_and_local_model_attestation():
    class Stream(httpx.AsyncByteStream):
        def __init__(self, value):
            self.value = json.dumps(value).encode()

        async def __aiter__(self):
            yield self.value

    def handler(request):
        body = json.loads(request.content)
        if request.url.path == "/api/show":
            return httpx.Response(200, stream=Stream({"details": {"format": "gguf"}}))
        assert "local video clip producer" in body["messages"][0]["content"]
        assert "at most two" not in body["messages"][0]["content"].lower()
        context = json.loads(body["messages"][-1]["content"])
        assert body["format"]["properties"]["candidate_id"]["enum"] == [context["candidate_id"]]
        return httpx.Response(200, stream=Stream({"done": True, "done_reason": "stop",
                                                  "message": {"content": json.dumps(response(context))}}))
    provider = OllamaProvider("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    request = {"candidate_id": "given", "text": "Texto fictício.", "first_3s_text": None}
    result = provider.generate_structured_output(request, schema=ProducedEvaluation, model="fixture")
    assert result.candidate_id == "given" and result.rubric.hook_first_3s is None
