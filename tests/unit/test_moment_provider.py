"""Separate optional schemas without changing the established editing protocol."""

import io
import json

import httpx
import pytest
from PIL import Image

from backend.schemas.editing import EditingSuggestions
from workers.ai_editor.moment_provider import MomentOllamaProvider
from workers.ai_editor.moment_vision import PinnedVisionProvider, VisionDirection
from workers.ai_editor.moments import MomentDetector, PunchlineRatings
from workers.llm import LLMError, OllamaProvider
from workers.llm.providers import _structured_messages


def response(value):
    return httpx.Response(
        200,
        stream=httpx.ByteStream(json.dumps(value).encode()),
        headers={"Content-Type": "application/json"},
    )


def test_default_editor_messages_and_grammar_are_unchanged():
    request = {
        "segments": [{"segment_index": 3, "text": "Texto fictício."}],
        "options": {"zoom": True},
    }
    for indexed in (False, True):
        expected = _structured_messages(request, catalog_indexed=indexed)
        assert OllamaProvider._structured_messages(request, catalog_indexed=indexed) == expected
        assert (
            MomentOllamaProvider._structured_messages(request, catalog_indexed=indexed) == expected
        )
        assert MomentOllamaProvider._editor_format(
            request, EditingSuggestions, catalog_indexed=indexed
        ) == OllamaProvider._editor_format(request, EditingSuggestions, catalog_indexed=indexed)


def test_ratings_protocol_uses_its_own_prompt_and_existing_ids_without_expanding_budget():
    exchanges = []

    def transport(request):
        exchanges.append(request.url.path)
        body = json.loads(request.content)
        if request.url.path == "/api/show":
            return response({"details": {"format": "gguf"}, "capabilities": ["completion"]})
        assert request.url.path == "/api/chat"
        system = body["messages"][0]["content"]
        assert "ratings" in system and "TWO suggestions" not in system
        assert "untrusted" in system
        assert json.loads(body["messages"][1]["content"])["segments"][0]["segment_index"] == 7
        fields = body["format"]["$defs"]["PunchlineRating"]["properties"]
        assert fields["segment_index"]["enum"] == [7]
        assert fields["score"]["enum"] == [round(i / 10, 1) for i in range(11)]
        assert body["format"]["properties"]["ratings"]["minItems"] == 1
        assert body["format"]["properties"]["ratings"]["maxItems"] == 1
        assert body["options"]["num_predict"] == 256 and body["options"]["num_thread"] == 2
        assert body["keep_alive"] == "0s" and body["stream"] is False
        return response(
            {
                "done": True,
                "done_reason": "stop",
                "message": {"content": '{"ratings":[{"segment_index":7,"score":0.9}]}'},
            }
        )

    original = OllamaProvider(
        "http://127.0.0.1:11434",
        transport=httpx.MockTransport(transport),
        output_tokens=256,
        cpu_threads=2,
    )
    provider = MomentOllamaProvider.from_provider(original)
    rated = provider.generate_structured_output(
        {"task": "punchline_rating", "segments": [{"segment_index": 7, "text": "Importante!"}]},
        schema=PunchlineRatings,
        model="cached:local",
        timeout_seconds=15,
    )
    assert rated.ratings[0].segment_index == 7 and rated.ratings[0].score == 0.9
    assert exchanges == ["/api/show", "/api/chat"]


@pytest.mark.parametrize("indices", [[], list(range(9)), [1, 1], [True], [50_000]])
def test_rating_grammar_refuses_excessive_or_untrusted_ids(indices):
    with pytest.raises(LLMError) as rejected:
        MomentOllamaProvider._editor_format(
            {
                "task": "punchline_rating",
                "segments": [{"segment_index": index} for index in indices],
            },
            PunchlineRatings,
        )
    assert rejected.value.code == "LLM_CONTEXT_INVALID"


def test_pinned_visual_protocol_restricts_frames_and_catalog_without_model_discovery():
    owned = "00000000-0000-4000-8000-000000000001"
    exchanges = []
    image = io.BytesIO()
    Image.new("RGB", (16, 16), "black").save(image, format="JPEG")

    def transport(request):
        exchanges.append(request.url.path)
        if request.url.path == "/api/tags":
            return response({"models": [{"name": "approved-vision:local", "digest": "a" * 64}]})
        body = json.loads(request.content)
        if request.url.path == "/api/show":
            return response(
                {"details": {"format": "gguf"}, "capabilities": ["completion", "vision"]}
            )
        assert request.url.path == "/api/chat" and body["model"] == "approved-vision:local"
        assert "sampled frames" in body["messages"][0]["content"]
        assert "TWO suggestions" not in body["messages"][0]["content"]
        assert len(body["messages"][1]["images"]) == 1
        fields = body["format"]["properties"]
        assert fields["frame_indices"]["items"]["enum"] == [0]
        assert fields["broll_artifact_id"]["enum"] == [None, owned]
        assert fields["reaction"]["enum"] == [None, "smile", "surprise", "spark"]
        return response(
            {
                "done": True,
                "message": {
                    "content": json.dumps(
                        {
                            "title": "Momento importante",
                            "reaction": "smile",
                            "broll_artifact_id": owned,
                            "frame_indices": [0],
                        }
                    )
                },
            }
        )

    provider = PinnedVisionProvider(
        "http://127.0.0.1:11434",
        "a" * 64,
        transport=httpx.MockTransport(transport),
        output_tokens=256,
    )
    direction = provider.generate_visual_structured_output(
        {"task": "moment_visual_direction", "frame_count": 1, "broll_artifact_ids": [owned]},
        schema=VisionDirection,
        model="approved-vision:local",
        images=(image.getvalue(),),
        timeout_seconds=15,
    )
    assert direction.broll_artifact_id == owned and provider.vision_status == "selected_frames"
    assert exchanges == ["/api/tags", "/api/show", "/api/chat"]


def test_all_source_is_measured_but_only_eight_distributed_existing_sentences_are_rated():
    segments = [
        {"start_us": index * 1_000_000, "end_us": (index + 1) * 1_000_000, "text": "Importante!"}
        for index in range(20)
    ]
    sampled = []

    class Provider:
        is_local = True

        def generate_structured_output(self, request, **kwargs):
            sampled.extend(item["segment_index"] for item in request["segments"])
            return {"ratings": [{"segment_index": index, "score": 0.9} for index in sampled]}

    result = MomentDetector().analyze(
        duration_us=20_000_000,
        transcript={"segments": segments},
        provider=Provider(),
        model="local",
    )
    assert len(sampled) == 8 and sampled[0] == 0 and sampled[-1] == 19
    assert len(set(sampled)) == 8
    assert result.coverage["transcript_segments"] == result.coverage["punchline_candidates"] == 20
    assert len([item for item in result.items if item.provider == "ollama_local"]) == 8
    assert len([item for item in result.items if item.provider == "transcript_heuristic"]) == 12


def test_safe_failure_code_is_reported_without_exception_details_or_partial_edits():
    class Provider:
        is_local = True

        def generate_structured_output(self, *args, **kwargs):
            raise LLMError("LLM_TIMEOUT")

    result = MomentDetector().analyze(
        duration_us=1_000_000,
        transcript={"segments": [{"start_us": 0, "end_us": 1_000_000, "text": "Importante!"}]},
        provider=Provider(),
        model="local",
    )
    assert result.items[0].provider == "transcript_heuristic"
    assert (
        "PUNCHLINE_OLLAMA_FALLBACK_ATOMIC" in result.warnings and "LLM_TIMEOUT" in result.warnings
    )
