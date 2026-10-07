"""Storage panel categories, cache cleanup, batch deletion and hardware readiness."""

import base64
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_ai_edit_api import ready
from test_brand_library import upload
from test_deletion import execute, preview, video_id_for

from backend.models import Project, User
from backend.services.hardware import HardwareCapabilityService
from backend.services.storage_categories import category, summarize


def cache_file(application, project_id, size=64):
    name = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=") + ".json"
    path = application.state.storage.root / "sc" / name
    path.parent.mkdir(exist_ok=True)
    document = {"version": "semantic-embedding-cache-v1", "project_id": str(project_id),
                "vector": [0.0] * size}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def foreign_project(application):
    with application.state.session_factory.begin() as session:
        user = User(id=uuid4(), local_code=f"other-{uuid4().hex[:8]}")
        session.add(user)
        session.flush()
        project = Project(id=uuid4(), user_id=user.id, title="Projeto de outra pessoa")
        session.add(project)
        session.flush()
        return project.id


def test_categories_cover_known_kinds_with_mime_fallback():
    assert category("source") == "videos" and category("music") == "music"
    assert category("clip_3") == category("clip_3_branded") == category("captions_1_srt") == "clips"
    assert category("preview_2") == "previews"
    assert category("thumbnail_preset_1_youtube") == category("thumbnail_1_0") == "thumbnails"
    assert category("BRAND_ASSET_" + "a" * 24) == category("EXTERNAL_ASSET") == "assets"
    assert category("transcript") == category("ai_edit_plan") == "analysis"
    assert category("proxy") == category("enhanced_voice_1") == "renders"
    assert category("temporary") == "temporaries" and category("semantic_cache") == "caches"
    assert category("quality_1", "application/json") == "analysis"
    assert category("upscale_1", "video/mp4") == "renders"
    assert category("mystery") == "other"


def test_categories_match_the_uppercased_registry_kinds():
    # MediaArtifact.kind is stored uppercased; a video MIME fallback must not hide exports.
    assert category("CLIP_1", "video/mp4") == category("CLIP_1_BRANDED", "video/mp4") == "clips"
    assert category("CAPTIONS_1_SRT", "application/x-subrip") == "clips"
    assert category("PREVIEW_2", "video/mp4") == "previews"
    assert category("THUMBNAIL_PRESET_0_YOUTUBE", "image/jpeg") == "thumbnails"
    assert category("THUMBNAIL_REPORT_0", "application/json") == "analysis"
    assert category("QUALITY_REPORT_0", "application/json") == "analysis"
    assert category("ENHANCED_VOICE_0", "audio/wav") == category("PROXY", "video/mp4") == "renders"
    assert category("RIFE_0", "video/mp4") == category("SAM2_MASK_0", "image/png") == "renders"
    assert category("TRANSCRIPT", "application/json") == category("AI_EDIT_PLAN") == "analysis"
    rows = summarize({"caches": 5, "videos": 10, "clips": 0})
    assert [r["id"] for r in rows] == ["videos", "caches"]
    assert rows[0]["label"] == "Vídeos originais"


def test_project_deletion_preview_has_friendly_categories_and_owned_cache(
    client, auth, project_id, mp4_header, application
):
    ready(client, auth, project_id, mp4_header, application)
    mine = cache_file(application, project_id)
    other = cache_file(application, uuid4())
    plan = preview(client, auth, project_id)
    friendly = {row["id"]: row for row in plan["friendly_categories"]}
    assert "videos" in friendly and friendly["caches"]["bytes"] == mine.stat().st_size
    assert plan["semantic_cache_skipped"] is False
    assert "sc/" not in json.dumps(plan)
    result = execute(client, auth, plan)
    assert result.status_code == 200, result.json()
    assert not mine.exists() and other.exists()


def test_brand_kit_image_hosted_by_a_video_blocks_only_that_video_deletion(
    client, auth, project_id, mp4_header, application
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    logo = upload(client, auth, project_id).json()["id"]
    kit_url = f"/v1/projects/{project_id}/brand-kit"
    assert client.put(kit_url, json={"logo_asset_id": logo}, headers=auth).status_code == 200
    video = video_id_for(application, clip_id)
    blocked = client.post(f"/v1/videos/{video}/deletion-preview", headers=auth)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "DELETION_BRAND_KIT_REFERENCE"
    assert client.delete(kit_url, headers=auth).status_code == 204
    plan = preview(client, auth, video, "videos")
    assert "assets" in {row["id"] for row in plan["friendly_categories"]}


def test_batch_preview_and_execute_are_independent_per_project(
    client, auth, project_id, mp4_header, application
):
    ready(client, auth, project_id, mp4_header, application)
    second = client.post("/v1/projects", headers=auth, json={"title": "Segundo projeto"}).json()["id"]
    missing = str(uuid4())
    url = "/v1/deletions/batch-preview"
    assert client.post(url, headers=auth, json={"project_ids": [second, second]}).status_code == 422
    assert client.post(url, json={"project_ids": [second]}).status_code == 401
    batch = client.post(url, headers=auth, json={"project_ids": [project_id, second, missing]})
    assert batch.status_code == 200, batch.text
    items = batch.json()["items"]
    assert [i["ok"] for i in items] == [True, True, False]
    assert items[2]["error"]["code"] == "NOT_FOUND"
    operations = [i["result"]["id"] for i in items if i["ok"]]
    run = "/v1/deletions/batch-execute"
    unconfirmed = client.post(run, headers=auth, json={"operation_ids": operations})
    assert unconfirmed.status_code == 422
    done = client.post(run, headers=auth, json={"operation_ids": operations, "confirmed": True})
    assert done.status_code == 200 and done.json()["deleted"] == 2
    assert client.get(f"/v1/projects/{project_id}", headers=auth).status_code == 404
    assert client.get(f"/v1/projects/{second}", headers=auth).status_code == 404


def test_usage_reports_categories_dates_and_cache(client, auth, project_id, mp4_header, application):
    ready(client, auth, project_id, mp4_header, application)
    cache_file(application, project_id)
    value = client.get("/v1/storage/usage", headers=auth).json()
    project = value["projects"][0]
    assert project["created_at"] and project["last_activity_at"] >= project["created_at"]
    assert {row["id"] for row in project["categories"]} >= {"videos"}
    assert value["caches"]["semantic_files"] == 1
    assert {row["id"] for row in value["categories"]} >= {"videos", "caches"}
    assert sum(row["bytes"] for row in project["categories"]) == project["bytes"]


def test_cache_cleanup_needs_matching_preview_and_keeps_other_owners(
    client, auth, project_id, application
):
    mine = cache_file(application, project_id)
    orphan = cache_file(application, uuid4())
    foreign = cache_file(application, foreign_project(application))
    (application.state.storage.root / "sc" / "notes.txt").write_text("kept", encoding="utf-8")
    plan = client.post("/v1/storage/cache-cleanup/preview", headers=auth).json()
    assert plan["files"] == 2 and plan["complete"] is True
    assert plan["bytes"] == mine.stat().st_size + orphan.stat().st_size
    url = "/v1/storage/cache-cleanup"
    assert client.post(url, headers=auth, json={"token": plan["token"]}).status_code == 422
    stale = client.post(url, headers=auth, json={"token": "0" * 64, "confirmed": True})
    assert stale.status_code == 409 and mine.exists()
    done = client.post(url, headers=auth, json={"token": plan["token"], "confirmed": True})
    assert done.status_code == 200, done.text
    assert done.json() == {"removed_files": 2, "removed_bytes": plan["bytes"]}
    assert not mine.exists() and not orphan.exists() and foreign.exists()
    assert (application.state.storage.root / "sc" / "notes.txt").exists()


def settings(**changes):
    values = dict(
        advanced_gpu_enabled=False, asr_model_path="/missing", director_ollama_enabled=False,
        director_ollama_model="", openclip_enabled=False, openclip_model_path=None,
        openclip_model_sha256=None, mediapipe_enabled=True, mediapipe_face_model_path="/m",
        deepfilter_enabled=False, audio_offline_verified=False, deepfilter_binary_path=None,
        deepfilter_model_path=None, diarization_enabled=False, pyannote_model_directory=None,
        pyannote_model_manifest_sha256=None, advanced_tracking_enabled=True,
        advanced_offline_verified=True, sam2_enabled=True, sam2_model_path="/s",
        sam2_source_root="/s", realesrgan_enabled=False, realesrgan_model_path=None,
        rife_enabled=False, rife_binary_path=None, rife_model_directory=None, ocio_enabled=False,
        otio_enabled=True, professional_quality_enabled=True, professional_thumbnails_enabled=True,
    )
    values.update(changes)
    return SimpleNamespace(**values)


def probes(cuda=None, memory=16 * 1024**3, cpus=8):
    return {
        "meminfo": lambda: (memory, memory // 2), "memory_limit": lambda: None,
        "cpu_quota": lambda: None, "nvidia_proc": lambda: None, "cpu_count": lambda: cpus,
        "torch_cuda": lambda: cuda, "find_spec": lambda name: object(),
    }


def statuses(report):
    return {f["id"]: (f["status"], f["reason"]) for f in report["features"]}


def test_hardware_matrix_marks_disabled_missing_and_cpu_only_features():
    report = HardwareCapabilityService(settings(), probes=probes()).report()
    rows = statuses(report)
    assert report["hardware"]["cuda"] == {
        "available": False, "device": None, "vram_total_bytes": None,
        "gpu_use_enabled": False, "reason": "GPU_USE_DISABLED",
    }
    assert rows["transcription"] == ("unavailable", "ASR_MODEL_MISSING")
    assert rows["openclip"] == ("unavailable", "DISABLED_BY_FLAG")
    assert rows["color"] == ("unavailable", "DISABLED_BY_FLAG")
    assert rows["object_tracking"] == ("available", None)
    assert rows["segmentation"] == ("slow", "CPU_ONLY")
    assert rows["word_alignment"] == ("unavailable", "NOT_INTEGRATED")
    assert {f["status"] for f in report["features"]} <= {"available", "slow", "requires_gpu",
                                                          "unavailable"}
    assert report["recommendations"]


def test_hardware_matrix_uses_cuda_only_when_gpu_use_is_enabled():
    cuda = {"device": "GPU fictícia", "vram_total_bytes": 6 * 1024**3}
    off = HardwareCapabilityService(settings(), probes=probes(cuda=cuda)).hardware()
    assert off["cuda"]["available"] is False
    report = HardwareCapabilityService(
        settings(advanced_gpu_enabled=True), probes=probes(cuda=cuda)
    ).report()
    assert report["hardware"]["cuda"]["device"] == "GPU fictícia"
    assert statuses(report)["segmentation"] == ("available", None)
    small = HardwareCapabilityService(settings(), probes=probes(memory=2 * 1024**3, cpus=1)).report()
    assert statuses(small)["object_tracking"] == ("slow", "LIMITED_CPU_OR_MEMORY")
    assert any("4 GiB" in text for text in small["recommendations"])


def test_hardware_route_is_authenticated(client, auth):
    assert client.get("/v1/system/hardware").status_code == 401
    response = client.get("/v1/system/hardware", headers=auth)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["version"] == "hardware-capabilities-v1"


@pytest.mark.parametrize("value,expected", [("false", "OCIO_DISABLED"), ("true", None)])
def test_ocio_switch_disables_bindings(monkeypatch, value, expected):
    from workers.advanced import color

    monkeypatch.setenv("STUDIO_OCIO_ENABLED", value)
    status = color.color_runtime_status()
    if expected:
        assert status == {"available": False, "provider": "opencolorio", "reason": expected}
    else:
        assert status.get("reason") != "OCIO_DISABLED"


def test_otio_switch_and_bytetrack_alias(monkeypatch, application):
    from backend.core.settings import Settings
    from workers.advanced.timeline import timeline_runtime_status

    monkeypatch.setenv("STUDIO_OTIO_ENABLED", "0")
    assert timeline_runtime_status()["reason"] == "OTIO_DISABLED"
    base = application.state.settings.model_dump()
    base = {k: v for k, v in base.items() if k not in {"bytetrack_enabled", "advanced_tracking_enabled"}}
    for secret in ("database_url", "redis_url", "local_api_token", "session_secret",
                   "pexels_api_key", "freesound_api_key", "elevenlabs_api_key"):
        base[secret] = getattr(application.state.settings, secret).get_secret_value()
    assert Settings(**base, bytetrack_enabled=True).advanced_tracking_enabled is True
    assert Settings(**base, bytetrack_enabled=False).advanced_tracking_enabled is False
    with pytest.raises(ValueError):
        Settings(**base, bytetrack_enabled=False, advanced_tracking_enabled=True)
