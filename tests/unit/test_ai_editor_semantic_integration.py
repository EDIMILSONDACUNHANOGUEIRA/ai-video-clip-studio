"""Actual prepare/Director/compiler flow with explicitly simulated encoders and media.

No model inference, external transport, real database, or user media is involved.
The strict evidence schemas, semantic indexer, owned catalog and layout are real.
"""

import copy
import hashlib
import json
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_ai_editor import FakeLLMProvider, context_document

from backend.models import MediaArtifact, Scene
from backend.schemas.editing import EditingOptions
from backend.schemas.landmarks import LandmarkRegion, LandmarkSample
from backend.schemas.understanding import VideoUnderstanding, VisualContext, VisualFrame
from storage.local import LocalStorageProvider
from workers.ai_editor import DirectorAgent
from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent
from workers.ai_editor.visual_context import VisualSamples
from workers.semantic.providers import SemanticError

PROJECT = UUID("00000000-0000-4000-8000-000000000951")
ASSET = UUID("00000000-0000-4000-8000-000000000952")
MODEL_HASH = "b" * 64
FACE_HASH = "c" * 64
ASSET_HASH = "d" * 64
# Signature-only bytes are intentional: both native decode boundaries are simulated.
SOURCE_IMAGES = (
    b"\xff\xd8\xfffictional-source-first-jpeg",
    b"\xff\xd8\xfffictional-source-second-jpeg",
)
ASSET_IMAGE = b"\xff\xd8\xfffictional-owned-asset-jpeg"
TIMES = (0, 5_000_000)


@pytest.mark.parametrize("encoder_failure", [False, True], ids=["semantic", "safe-fallback"])
def test_enabled_semantic_evidence_reaches_director_without_mutating_frozen_models(
    monkeypatch, tmp_path, encoder_failure
):
    import workers.semantic.indexer as semantic_module
    import workers.tasks.ai_editing as task

    options = EditingOptions(
        category="educational", local_visual_assets=True, subject_aware_layout=True
    )
    samples = VisualSamples(
        context=VisualContext(
            frames=[
                VisualFrame(
                    time_us=time_us,
                    reasons=["coverage"],
                    brightness=0.5,
                    sha256=hashlib.sha256(image).hexdigest(),
                    landmarks=LandmarkSample(
                        time_us=time_us,
                        provider="mediapipe_tasks",
                        face_available=True,
                        boxes=[LandmarkRegion(
                            kind="face", x=0.3, y=0.72, width=0.4, height=0.2,
                        )],
                        model_hashes={"face": FACE_HASH},
                    ),
                )
                for time_us, image in zip(TIMES, SOURCE_IMAGES, strict=True)
            ],
        ),
        images=SOURCE_IMAGES,
    )
    original_samples = samples.context.model_dump_json()
    builder_contexts, encoders, previews = [], [], []

    def simulated_sample_extraction(_builder, source, metadata, context, **kwargs):
        assert source == tmp_path / "fictional-source.mp4"
        assert metadata == {"width": 1080, "height": 1920}
        assert kwargs["landmarks"] is not None
        builder_contexts.append(context)
        return samples

    class FakeOpenCLIPProvider:
        """Deterministic vectors; the model hash here is fictional test provenance."""

        def __init__(self, model_path, model_sha256, *, cpu_threads, check, offload=None):
            assert model_path == "fictional-checkpoint-never-read.safetensors"
            assert model_sha256 == MODEL_HASH and cpu_threads == 2
            assert offload is None  # GPU offload is off: the CPU path never reads the GPU heartbeat
            self.model_sha256 = model_sha256
            self.calls = []
            encoders.append(self)

        def encode(self, images, texts, *, timeout_seconds, check):
            check()
            assert 0 < timeout_seconds <= 30
            self.calls.append((images, texts))
            if encoder_failure:
                raise SemanticError("OPENCLIP_TIMEOUT")
            # Technology and data center rank positively; no detection is claimed.
            return (
                tuple((1, 0, 0) for _image in images),
                tuple(
                    (1, 0, 0) if "technology computer" in text
                    else (0.9, 0.1, 0) if "data center" in text
                    else (-1, 0, 0)
                    for text in texts
                ),
            )

    def simulated_asset_preview(_indexer, path):
        assert path == tmp_path / "fictional-owned.mp4"
        previews.append(path)
        return ASSET_IMAGE

    row = SimpleNamespace(
        id=ASSET, project_id=PROJECT, kind="EXTERNAL_ASSET",
        checksum=ASSET_HASH, storage_key="fictional/owned.mp4",
        metadata_json={
            "provider": "local", "license": "owned", "authorization_declared": True,
            "normalization": "asset-normalization-v1", "kind": "image",
            "topic": "technology", "duration_us": 2_000_000,
        },
    )
    queried_models = []

    @contextmanager
    def sessions():
        class FictionalSession:
            def scalars(self, statement):
                model = statement.column_descriptions[0]["entity"]
                queried_models.append(model)
                if model is Scene:
                    assert statement._limit_clause.value == 15000
                    return []
                assert model is MediaArtifact and statement._limit_clause.value == 256
                assert PROJECT in statement.compile().params.values()
                return [row]

        yield FictionalSession()

    def verified_path(key, checksum):
        assert key == row.storage_key and checksum == ASSET_HASH
        return tmp_path / "fictional-owned.mp4"

    provider = FakeLLMProvider()
    received = []

    class CapturingDirector(DirectorAgent):
        def direct(self, context, options=None, **kwargs):
            received.append(kwargs)
            return super().direct(context, options, **kwargs)

    director = CapturingDirector(provider=provider)
    storage = LocalStorageProvider(tmp_path / "fictional-cache")
    monkeypatch.setattr(task.VisualContextBuilder, "build", simulated_sample_extraction)
    monkeypatch.setattr(semantic_module, "OpenCLIPProvider", FakeOpenCLIPProvider)
    monkeypatch.setattr(
        semantic_module.SemanticMediaIndexer, "_asset_image", simulated_asset_preview
    )
    monkeypatch.setattr(task, "create_storage", lambda _settings: storage)
    monkeypatch.setattr(task.DirectorAgent, "from_settings", lambda _settings: director)
    transcript = context_document()
    transcript["segments"][0]["text"] = "Importante conceito Python e software."
    transcript.update(status="COMPLETED", quality={"word_timestamps": "complete"})
    original_transcript = copy.deepcopy(transcript)
    target = {
        "clip_id": str(UUID(int=953)), "revision_id": str(UUID(int=954)),
        "document": {
            "start_us": 0, "end_us": 20_000_000, "captions": [], "music_asset_id": None,
        },
    }
    compiled, report, _plan_id, new = task.prepare_ai_edit(
        target, transcript, None,
        configuration={"ai_edit_options": options.model_dump(mode="json")},
        settings=SimpleNamespace(
            ai_editor_enabled=True, analysis_timeout_seconds=120,
            sfx_library_root=str(tmp_path / "fictional-sfx"),
            ffmpeg_path="not-executed-ffmpeg", ffprobe_path="not-executed-ffprobe",
            openclip_enabled=True, visual_cpu_threads=2, visual_analysis_timeout_seconds=30,
            openclip_model_path="fictional-checkpoint-never-read.safetensors",
            openclip_model_sha256=MODEL_HASH, mediapipe_enabled=False,
        ),
        sessions=sessions, duration=20_000_000, video_id=transcript["video_id"],
        original_job_id=UUID(int=955), job_id=UUID(int=956), project_id=PROJECT,
        workspace=tmp_path, verified_path=verified_path,
        remaining=lambda seconds: seconds, cancelled=lambda: False, audio_origin_us=0,
        source=tmp_path / "fictional-source.mp4",
        source_metadata={"width": 1080, "height": 1920},
    )

    assert new and target["ai_new_revision"] is True
    assert report["proposal"]["llm_status"] == "applied"
    assert report["workflow"]["compilation_review"]["status"] == "approved"
    assert compiled.visuals == ()  # Empty simulated LLM suggestions are respected.
    assert queried_models == [Scene, MediaArtifact]
    assert len(received) == len(provider.requests) == len(encoders) == 1
    received_understanding = received[0]["understanding"]
    assert isinstance(received_understanding, VideoUnderstanding)
    assert received[0]["images"] == SOURCE_IMAGES
    assert received[0]["visual_catalog"][0].eligible_segment_indices == [0]
    assert samples.context.semantic is None
    assert samples.context.model_dump_json() == original_samples
    assert transcript == original_transcript
    assert builder_contexts[0].word_timestamps_complete

    saved = VideoUnderstanding.model_validate(received_understanding.model_dump())
    assert report["understanding"] == saved.model_dump(mode="json")
    assert tuple(frame.time_us for frame in saved.visual.frames) == TIMES
    assert all(frame.landmarks.model_hashes == {"face": FACE_HASH} for frame in saved.visual.frames)
    semantic = saved.visual.semantic
    assert semantic is not None and semantic.available is (not encoder_failure)
    request = provider.requests[0]
    assert request["visual_catalog"] == [{
        "artifact_id": str(ASSET), "kind": "image", "topic": "technology",
        "eligible_segment_indices": [0],
    }]
    if encoder_failure:
        assert not semantic.samples and semantic.model_sha256 is None
        assert semantic.warnings == ["OPENCLIP_TIMEOUT"]
        assert saved.semantic_catalog == [] and not previews
        assert len(encoders[0].calls) == 1
    else:
        assert semantic.model_sha256 == MODEL_HASH
        assert tuple(sample.time_us for sample in semantic.samples) == TIMES
        assert all(sample.matches[0].topic == "technology" for sample in semantic.samples)
        assert [match.model_dump() for match in saved.semantic_catalog] == [{
            "artifact_id": str(ASSET), "cosine": 1.0, "model": "ViT-B-32",
            "model_sha256": MODEL_HASH,
        }]
        assert len(encoders[0].calls) == 2 and len(previews) == 1
        assert request["understanding"]["semantic_catalog"] == [{
            "artifact_id": str(ASSET), "cosine": 1.0, "model": "ViT-B-32",
        }]
    assert request["understanding"]["visual"]["semantic"]["available"] is (not encoder_failure)
    transport = json.dumps(request)
    assert MODEL_HASH not in transport and FACE_HASH not in transport
    assert "fictional-source" not in transport and "fictional-checkpoint" not in transport

    # The same strict evidence reaches the actual layout even if OpenCLIP is unavailable.
    layout = SubjectAwareLayoutAgent().configure(
        style="Minimal", visual=saved.visual, crop_plan={"mode": "center"},
        source_width=1080, source_height=1920, start_us=0, end_us=20_000_000,
    )
    assert layout.changed and layout.reason == "sampled_safe_position"
    assert len(layout.observed_regions) == 2
    manual = SubjectAwareLayoutAgent().configure(
        style={"x": 0.4}, visual=saved.visual, crop_plan={"mode": "center"},
        source_width=1080, source_height=1920, start_us=0, end_us=20_000_000,
    )
    assert not manual.changed and manual.reason == "manual_position_preserved"
