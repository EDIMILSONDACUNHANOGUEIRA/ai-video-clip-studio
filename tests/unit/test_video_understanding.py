"""Fictitious evidence and mock local HTTP; no model download or personal media."""

import json

import httpx
import pytest
from pydantic import ValidationError
from test_ai_editor import FakeLLMProvider, context, measured_audio

from backend.schemas.agents import EditingPlan
from backend.schemas.editing import EditingOptions, EditingSuggestions
from backend.schemas.understanding import VisualContext
from workers.ai_editor.agents import DirectorAgent
from workers.ai_editor.understanding import VideoUnderstandingAgent
from workers.ai_editor.visual_context import VisualContextBuilder
from workers.llm import LLMError, OllamaProvider


def test_understanding_preserves_canonical_audio_and_reports_missing_signals():
    source = context(start_us=1_000_000, end_us=8_000_000, audio=measured_audio())
    result = VideoUnderstandingAgent().analyze(source)
    assert result.start_us == 1_000_000
    assert result.audio.available and result.audio.peak_rms == 0.08
    assert result.audio.pauses[0].start_us == 2_000_000
    assert result.important_moments[0].start_us == 1_000_000
    assert result.topics and result.narrative_method == "transcript_heuristic"
    assert {"visual", "speakers", "objects", "emotion", "embeddings"} <= set(result.missing_signals)
    assert "audio" not in result.missing_signals


def test_missing_audio_is_not_zero_volume_and_no_speakers_are_invented():
    result = VideoUnderstandingAgent().analyze(context(segments=[], scenes=[]))
    assert result.audio.mean_rms is None and not result.audio.available
    assert not result.important_moments and not result.topics
    assert {"audio", "visual", "speakers"} <= set(result.missing_signals)


def test_sampling_prioritizes_boundaries_and_key_moments_without_all_frames():
    source = context(key_segment_indices=[1])
    selected = VisualContextBuilder.select(source)
    assert len(selected) <= 8
    assert selected[0][0] == 0 and selected[-1][0] == 19_900_000
    assert any(t == 5_000_000 and "key_moment" in reasons for t, reasons in selected)
    assert [t for t, _ in selected] == sorted(set(t for t, _ in selected))


def test_director_receives_measured_context_and_returns_formal_plan():
    fake = FakeLLMProvider()
    result = DirectorAgent(provider=fake, model="fake").direct(context(), EditingOptions())
    assert isinstance(result, EditingPlan)
    assert fake.requests[0]["understanding"]["missing_signals"]
    assert "images" not in result.model_dump_json()


def test_director_transport_preserves_measurements_without_storage_metadata_or_duplicates():
    source = context(audio=measured_audio())
    visual = VisualContext.model_validate(
        {
            "face_detection_available": True,
            "frames": [
                {
                    "time_us": 3_000_000,
                    "reasons": ["coverage"],
                    "brightness": 0.5,
                    "sha256": "a" * 64,
                    "faces": [{"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}],
                }
            ],
        }
    )
    understanding = VideoUnderstandingAgent().analyze(source, visual=visual)
    before = understanding.model_dump_json()
    fake = FakeLLMProvider()
    directed = DirectorAgent(provider=fake, model="fake").direct(
        source, understanding=understanding
    )
    wire = fake.requests[0]["understanding"]
    assert "video_id" not in wire and "version" not in wire
    category = wire["category"]
    assert (
        "category" not in category
        and "features" not in category
        and "missing_signals" not in category
    )
    for key in ("confidence", "method", "confidence_calibrated", "evidence"):
        assert category[key] == getattr(understanding.category, key)
    assert str(source.video_id) not in json.dumps(fake.requests[0])
    assert wire["audio"] == understanding.audio.model_dump(mode="json", exclude_none=True)
    assert wire["important_moments"] == [
        m.model_dump(mode="json") for m in understanding.important_moments
    ]
    assert wire["missing_signals"] == understanding.missing_signals
    frame = wire["visual"]["frames"][0]
    assert "sha256" not in frame and frame["time_us"] == 3_000_000
    assert frame["brightness"] == 0.5 and frame["faces"] == visual.frames[0].model_dump()["faces"]
    assert understanding.model_dump_json() == before
    assert directed.understanding.model_dump_json() == before


def test_director_retains_distinct_understanding_category_in_transport():
    source = context()
    understanding = VideoUnderstandingAgent().analyze(source, category="gameplay")
    fake = FakeLLMProvider()
    DirectorAgent(provider=fake, model="fake").direct(
        source, EditingOptions(category="educational"), understanding=understanding
    )
    assert fake.requests[0]["understanding"]["category"]["category"] == "gameplay"
    assert fake.requests[0]["category"] == "educational"


def test_director_blocks_evidence_or_image_mismatch_before_llm():
    fake = FakeLLMProvider()
    understanding = VideoUnderstandingAgent().analyze(context(start_us=1_000_000))
    with pytest.raises(ValueError):
        DirectorAgent(provider=fake).direct(context(), understanding=understanding)
    with pytest.raises(ValueError):
        DirectorAgent(provider=fake).direct(context(), images=(b"fake",))
    assert not fake.requests


@pytest.mark.parametrize("change", ["outside", "duplicates", "fake_faces"])
def test_visual_evidence_rejects_corrupt_bounds(change):
    frame = dict(time_us=3_000_000, reasons=["coverage"], brightness=0.5, sha256="a" * 64)
    doc = {"frames": [frame]}
    if change == "outside":
        frame["brightness"] = 1.1
    if change == "duplicates":
        doc["frames"].append(dict(frame))
    if change == "fake_faces":
        frame["faces"] = [dict(x=0.1, y=0.1, width=0.2, height=0.2)]
    with pytest.raises(ValidationError):
        VisualContext.model_validate(doc)


@pytest.mark.parametrize("vision", ["configured", "installed", "absent", "cloud"])
def test_local_ollama_discovers_vision_before_sending_images(vision):
    calls = []
    jpeg = b"\xff\xd8synthetic\xff\xd9"

    def reply(status, *, json):
        import json as encoder

        return httpx.Response(status, stream=httpx.ByteStream(encoder.dumps(json).encode()))

    def handler(request):
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/api/show":
            model = body["model"]
            return reply(
                200,
                json={
                    "details": {"format": "gguf"},
                    "capabilities": ["vision"]
                    if vision == "configured" or model == "vision-local"
                    else ["completion"],
                    **({"remote_host": "example.invalid"} if model == "vision-cloud" else {}),
                },
            )
        if request.url.path == "/api/tags":
            return reply(
                200,
                json={
                    "models": [
                        {"name": "vision-local" if vision == "installed" else "vision-cloud"}
                    ]
                    if vision in {"installed", "cloud"}
                    else []
                },
            )
        return reply(
            200,
            json={
                "done": True,
                "done_reason": "stop",
                "message": {"content": '{"suggestions":[]}'},
            },
        )

    provider = OllamaProvider("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    result = provider.generate_visual_structured_output(
        {}, schema=EditingSuggestions, model="llama3.2:1b", images=(jpeg,)
    )
    assert not result.suggestions
    chat = calls[-1][2]
    assert ("images" in chat["messages"][-1]) == (vision in {"configured", "installed"})
    assert chat["model"] == ("vision-local" if vision == "installed" else "llama3.2:1b")
    assert all("images" not in body for _, path, body in calls if path != "/api/chat")


def test_cloud_and_invalid_images_never_send_private_context():
    calls = []
    provider = OllamaProvider(
        "https://external.invalid", transport=httpx.MockTransport(lambda r: calls.append(r))
    )
    with pytest.raises(LLMError):
        provider.generate_visual_structured_output(
            {"private": "fictional"}, schema=EditingSuggestions, model="model", images=(b"fake",)
        )
    assert not calls
    provider = OllamaProvider(
        "http://127.0.0.1:11434", transport=httpx.MockTransport(lambda r: calls.append(r))
    )
    with pytest.raises(LLMError):
        provider.generate_visual_structured_output(
            {}, schema=EditingSuggestions, model="model", images=(b"fake",)
        )
    assert not calls
