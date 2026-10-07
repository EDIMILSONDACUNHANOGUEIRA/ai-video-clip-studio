"""Real local queue, offline ASR, selection, captions and immutable rerender."""

import hashlib
import os
import secrets
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from celery import Celery
from fastapi.testclient import TestClient
from test_queue import (
    _migrate_isolated_schema,
    _opt_in,
    _real_worker,
    _source_checksum,
    _wait_consumed,
)

from backend.api.main import create_app
from backend.core.settings import Settings
from backend.services.music_validation import QueuedMusicValidation
from workers.rendering.media import FFmpegRunner, MediaProbe

pytestmark = [pytest.mark.queue, pytest.mark.asr_real, pytest.mark.real_media]


def terminal(client, auth, job_id, process):
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        assert process.poll() is None
        snapshot = client.get(f"/v1/jobs/{job_id}", headers=auth).json()
        if snapshot["status"] in {"COMPLETED", "FAILED"}:
            return snapshot
        time.sleep(0.25)
    pytest.fail(
        "The complete offline pipeline did not finish within its test budget.", pytrace=False
    )


def test_real_offline_clip_and_editor_rerender(tmp_path):
    __tracebackhide__ = True
    model = os.environ.get("STUDIO_TEST_ASR_MODEL_DIR")
    audio = os.environ.get("STUDIO_TEST_ASR_AUDIO_PATH")
    if not model or not audio:
        pytest.skip("Explicit local model and fictitious speech fixture are required.")
    database, redis_url, ffmpeg, ffprobe = _opt_in()
    project_root = Path(__file__).resolve().parents[2]
    identifier = uuid4().hex
    private_url = _migrate_isolated_schema(database, f"studio_mvp_{identifier}", project_root)
    fixture = tmp_path / "fictitious-speech.mp4"
    command = [
        ffmpeg,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=30:duration=33",
        "-i",
        audio,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        "-map_metadata",
        "-1",
        "-movflags",
        "+faststart",
        str(fixture),
    ]
    result = subprocess.run(command, capture_output=True, timeout=45, shell=False)
    assert result.returncode == 0, "Could not create fictitious speech media."
    content = fixture.read_bytes()
    checksum = hashlib.sha256(content).hexdigest()
    settings = Settings(
        database_url=private_url,
        redis_url=redis_url,
        local_api_token=secrets.token_urlsafe(48),
        session_secret=secrets.token_urlsafe(48),
        local_user_id=uuid4(),
        storage_root=Path(os.environ.get("STUDIO_RUNTIME_TEST_DIR", str(tmp_path)))
        / ("m" + identifier[:8]),
        allowed_hosts=["testserver"],
        allowed_origins=["http://testserver"],
        ffmpeg_path=ffmpeg,
        ffprobe_path=ffprobe,
        asr_model_path=Path(model),
        asr_cpu_threads=2,
        media_timeout_seconds=120,
        asr_timeout_seconds=180,
        render_timeout_seconds=180,
        job_lease_seconds=60,
        broker_visibility_timeout=7200,
        dispatcher_enabled=False,
        _env_file=None,
    )
    queue, hostname = f"studio_mvp_{identifier}", f"studio-mvp-{identifier}@isolated"
    celery = Celery(f"studio-mvp-{identifier}", broker=redis_url, set_as_current=False)
    celery.conf.update(
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,
        task_publish_retry=False,
        broker_connection_timeout=3,
        broker_transport_options={"visibility_timeout": 7200},
    )

    def publish(job_id):
        celery.send_task("studio.ingest", args=[job_id], queue=queue)

    def send(name, payload, *, expires_seconds):
        celery.send_task(name, args=[payload], queue=queue, expires=expires_seconds)

    # Music is probed and decoded by the real worker, as in production (never by the API).
    application = create_app(
        settings, publisher=publish, music_validation=QueuedMusicValidation(settings, sender=send)
    )
    auth = {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}
    try:
        with TestClient(application) as client:
            with _real_worker(celery, settings, project_root, tmp_path, queue, hostname) as process:
                project_id = client.post(
                    "/v1/projects",
                    headers=auth,
                    json={"title": "Fictitious offline pipeline", "duration_preset": "15_30"},
                ).json()["id"]
                uploaded = client.post(
                    f"/v1/projects/{project_id}/videos",
                    headers=auth,
                    files={"file": ("synthetic.mp4", content, "video/mp4")},
                    data={"authorized": "true"},
                )
                assert uploaded.status_code == 201
                video_id = uploaded.json()["id"]
                queued = client.post(
                    f"/v1/projects/{project_id}/processing-jobs",
                    headers=auth | {"Idempotency-Key": f"clips-{identifier}"},
                    json={
                        "video_id": video_id,
                        "pipeline": "clips",
                        "language": "en",
                        "max_clips": 1,
                        "caption_style": "Bold",
                    },
                )
                assert queued.status_code == 202
                job_id = queued.json()["id"]
                assert application.state.dispatcher.tick() == 1
                completed = terminal(client, auth, job_id, process)
                assert completed["status"] == "COMPLETED", completed.get("error")
                assert completed["clip_count"] == 1 and completed["outcome"] == "rendered"
                kinds = {a["kind"] for a in completed["artifacts"]}
                assert {
                    "PROXY",
                    "AUDIO",
                    "TRANSCRIPT",
                    "CLIP_1",
                    "CAPTIONS_1_SRT",
                    "CAPTIONS_1_VTT",
                    "CAPTIONS_1_ASS",
                } <= kinds
                transcript = client.get(f"/v1/jobs/{job_id}/transcript", headers=auth).json()
                assert len(transcript["text"].split()) > 20 and transcript["language"] == "en"
                assert transcript["language_probability"] is None
                for segment in transcript["segments"]:
                    assert 0 <= segment["start_us"] < segment["end_us"] <= 33_000_000
                clips = client.get(f"/v1/projects/{project_id}/clips", headers=auth).json()
                assert len(clips) == 1
                clip = clips[0]
                original_url = clip["artifacts"][0]["content_url"]
                assert client.get(original_url).status_code == 401
                assert (
                    client.get(original_url, headers=auth | {"Range": "bytes=0-31"}).status_code
                    == 206
                )
                original = client.get(original_url, headers=auth).content
                original_hash = hashlib.sha256(original).hexdigest()
                exported = tmp_path / "original-clip.mp4"
                exported.write_bytes(original)
                runner = FFmpegRunner(ffmpeg, ffprobe, 30)
                metadata = MediaProbe(runner).inspect(exported)
                assert metadata["width"] == 1080 and metadata["height"] == 1920
                assert metadata["video_codec"] == "h264" and metadata["audio_codec"] == "aac"
                runner.decode(exported)
                artifact_ids = {a["id"] for a in completed["artifacts"]}
                publish(job_id)
                _wait_consumed(celery, hostname, 2)
                assert {
                    a["id"]
                    for a in client.get(f"/v1/jobs/{job_id}", headers=auth).json()["artifacts"]
                } == artifact_ids
                doc = clip["document"]
                edit_body = doc | {
                    "expected_revision": 1,
                    "end_us": doc["end_us"] - 500_000,
                    "crop_mode": "fit",
                    "volume": 0.5,
                    "captions": [],
                }
                revised = client.patch(f"/v1/clips/{clip['id']}", headers=auth, json=edit_body)
                assert revised.status_code == 200 and revised.json()["revision"] == 2
                assert (
                    client.patch(
                        f"/v1/clips/{clip['id']}", headers=auth, json=edit_body
                    ).status_code
                    == 409
                )
                rerender = client.post(
                    f"/v1/clips/{clip['id']}/renders",
                    headers=auth | {"Idempotency-Key": f"render-{identifier}"},
                )
                assert rerender.status_code == 202 and application.state.dispatcher.tick() == 1
                done = terminal(client, auth, rerender.json()["id"], process)
                assert done["status"] == "COMPLETED", done.get("error")
                latest = client.get(f"/v1/clips/{clip['id']}", headers=auth).json()
                assert latest["revision"] == 2 and len(latest["artifacts"]) == 1
                assert latest["artifacts"][0]["id"] != clip["artifacts"][0]["id"]
                assert (
                    hashlib.sha256(client.get(original_url, headers=auth).content).hexdigest()
                    == original_hash
                )
                assert (
                    client.get(f"/v1/clips/{clip['id']}/revisions/1", headers=auth).json() == clip
                )
                assert _source_checksum(application, video_id) == (checksum, checksum)
                # A new revision combines authorized music and optional pacing;
                # the prior source, clip, revision and music remain immutable.
                music_path = tmp_path / "fictitious-music.wav"
                music_result = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-v",
                        "error",
                        "-nostdin",
                        "-n",
                        "-f",
                        "lavfi",
                        "-i",
                        "sine=frequency=660:sample_rate=48000:duration=3",
                        "-c:a",
                        "pcm_s16le",
                        str(music_path),
                    ],
                    capture_output=True,
                    timeout=30,
                    shell=False,
                )
                assert music_result.returncode == 0
                music_content = music_path.read_bytes()
                music_upload = client.post(
                    f"/v1/projects/{project_id}/music-assets",
                    headers=auth,
                    files={"file": ("fictitious.wav", music_content, "audio/wav")},
                    data={"authorized": "true"},
                )
                assert music_upload.status_code == 201
                asset = music_upload.json()
                previous = latest
                previous_url = latest["artifacts"][0]["content_url"]
                previous_hash = hashlib.sha256(
                    client.get(previous_url, headers=auth).content
                ).hexdigest()
                updated_body = latest["document"] | {
                    "expected_revision": 2,
                    "start_us": 0,
                    "end_us": 30_000_000,
                    "music_asset_id": asset["id"],
                    "music_volume": 0.2,
                    "music_offset_us": 250_000,
                    "music_ducking": True,
                    "remove_silence": True,
                    "silence_min_us": 300_000,
                    "silence_padding_us": 50_000,
                }
                changed = client.patch(f"/v1/clips/{clip['id']}", headers=auth, json=updated_body)
                assert changed.status_code == 200 and changed.json()["revision"] == 3
                final_job = client.post(
                    f"/v1/clips/{clip['id']}/renders",
                    headers=auth | {"Idempotency-Key": f"music-{identifier}"},
                )
                assert final_job.status_code == 202 and application.state.dispatcher.tick() == 1
                final = terminal(client, auth, final_job.json()["id"], process)
                assert final["status"] == "COMPLETED", final.get("error")
                final_clip = client.get(f"/v1/clips/{clip['id']}", headers=auth).json()
                audit = final_clip["artifacts"][0]["metadata"]
                assert audit["music"]["volume"] == 0.2 and audit["music"]["ducking"] is True
                assert "path" not in audit["music"]
                edl = audit["edit_decision_list"]
                assert edl["output_duration_us"] == audit["pacing"]["output_duration_us"]
                assert 1_000_000 <= edl["output_duration_us"] <= 30_000_000
                assert (
                    final_clip["score"] == clip["score"]
                    and final_clip["score_scope"] == "original_selection"
                )
                final_export = tmp_path / "music-edited.mp4"
                final_export.write_bytes(
                    client.get(final_clip["artifacts"][0]["content_url"], headers=auth).content
                )
                final_metadata = MediaProbe(runner).inspect(final_export)
                assert abs(final_metadata["duration_us"] - edl["output_duration_us"]) <= 70_000
                assert final_metadata["audio_codec"] == "aac"
                runner.decode(final_export)
                assert client.get(asset["content_url"], headers=auth).content == music_content
                assert (
                    hashlib.sha256(client.get(previous_url, headers=auth).content).hexdigest()
                    == previous_hash
                )
                assert (
                    client.get(f"/v1/clips/{clip['id']}/revisions/2", headers=auth).json()
                    == previous
                )
                assert (
                    hashlib.sha256(client.get(original_url, headers=auth).content).hexdigest()
                    == original_hash
                )
                assert _source_checksum(application, video_id) == (checksum, checksum)
                # Phase two: actual ASR -> grounded plan -> a new immutable render.
                # Restore canonical captions explicitly in a manual revision first.
                ai_base = client.patch(
                    f"/v1/clips/{clip['id']}",
                    headers=auth,
                    json=final_clip["document"] | {"expected_revision": 3, "captions": None},
                )
                assert ai_base.status_code == 200 and ai_base.json()["revision"] == 4
                ai_url = f"/v1/clips/{clip['id']}/ai-edits"
                ai_headers = auth | {"Idempotency-Key": f"ai-{identifier}"}
                ai_body = {
                    "expected_revision": 4,
                    "options": {
                        "category": "educational",
                        "remove_pauses": True,
                        "transitions": True,
                        "sound_effects": True,
                    },
                }
                ai_job = client.post(ai_url, headers=ai_headers, json=ai_body)
                assert ai_job.status_code == 202 and application.state.dispatcher.tick() == 1
                ai_done = terminal(client, auth, ai_job.json()["id"], process)
                assert ai_done["status"] == "COMPLETED", ai_done.get("error")
                assert "AI_EDIT_PLAN" in {a["kind"] for a in ai_done["artifacts"]}
                ai_clip = client.get(f"/v1/clips/{clip['id']}", headers=auth).json()
                assert ai_clip["revision"] == 5 and "__ai_edit" not in ai_clip["document"]
                plan_url = ai_clip["ai_edit"]["content_url"]
                assert client.get(plan_url).status_code == 401
                report_content = client.get(plan_url, headers=auth).content
                import json

                report = json.loads(report_content)
                assert report["compilation"]["executed"] is True
                assert report["workflow"]["version"] == "director-tools-reviewer-v1"
                assert report["workflow"]["compilation_review"]["status"] == "approved"
                assert report["workflow"]["render_review"]["status"] == "approved"
                assert report["compilation"]["tools"]["version"] == "editor-tools-v1"
                assert report["compilation"]["caption_cue_count"] > 0
                assert report["proposal"]["llm_status"] == "disabled"
                assert ai_clip["document"]["music_volume"] == 0.07
                ai_export = tmp_path / "ai-output.mp4"
                ai_export.write_bytes(
                    client.get(ai_clip["artifacts"][0]["content_url"], headers=auth).content
                )
                ai_metadata = MediaProbe(runner).inspect(ai_export)
                assert ai_metadata["audio_codec"] == "aac"
                assert (
                    abs(ai_metadata["duration_us"] - report["compilation"]["output_duration_us"])
                    <= 70_000
                )
                runner.decode(ai_export)
                assert client.post(
                    ai_url, headers=ai_headers, json=ai_body
                ).json() == ai_job.json() | {"status": "COMPLETED"}
                replay = client.post(
                    f"/v1/clips/{clip['id']}/renders?revision=5",
                    headers=auth | {"Idempotency-Key": f"ai-replay-{identifier}"},
                )
                assert replay.status_code == 202 and application.state.dispatcher.tick() == 1
                replay_done = terminal(client, auth, replay.json()["id"], process)
                assert replay_done["status"] == "COMPLETED", replay_done.get("error")
                replay_clip = client.get(f"/v1/clips/{clip['id']}", headers=auth).json()
                assert replay_clip["revision"] == 5 and len(replay_clip["artifacts"]) == 2
                assert client.get(plan_url, headers=auth).content == report_content
                assert (
                    hashlib.sha256(client.get(original_url, headers=auth).content).hexdigest()
                    == original_hash
                )
                assert (
                    hashlib.sha256(client.get(previous_url, headers=auth).content).hexdigest()
                    == previous_hash
                )
                assert _source_checksum(application, video_id) == (checksum, checksum)
                # Public-topic search/import uses simulated HTTPS responses, then the
                # actual queue renders and replays the owned normalized visual asset.
                exercise_cached_ai_assets(
                    client,
                    auth,
                    settings,
                    application,
                    process,
                    replay_clip,
                    identifier,
                    tmp_path,
                    runner,
                )
    finally:
        application.state.engine.dispose()
        celery.close()


def exercise_cached_ai_assets(
    client, auth, settings, application, process, base, identifier, tmp_path, runner
):

    import cv2
    import numpy as np
    from pydantic import SecretStr

    from workers.tasks.assets import process_asset_job

    class PublicFixtureHTTP:
        def json(self, url, **kwargs):
            return {
                "photos": [
                    {
                        "id": 17,
                        "photographer": "Synthetic test fixture",
                        "url": "https://www.pexels.com/photo/fictitious-17/",
                        "src": {"large": "https://images.pexels.com/photos/17/fictitious.jpg"},
                    }
                ]
            }

        def request(self, url, **kwargs):
            _, image = cv2.imencode(".png", np.full((180, 320, 3), (0, 0, 240), dtype=np.uint8))
            return image.tobytes()

    settings.pexels_enabled = True
    settings.pexels_api_key = SecretStr("fictitious-key-no-provider-call")
    url = f"/v1/clips/{base['id']}/asset-jobs"
    payload = {
        "provider": "pexels",
        "kind": "image",
        "topic": "nature",
        "public_query_authorized": True,
    }
    search = client.post(
        url, headers=auth | {"Idempotency-Key": f"asset-search-{identifier}"}, json=payload
    )
    assert search.status_code == 202
    http = PublicFixtureHTTP()
    process_asset_job(
        search.json()["id"], settings, session_factory=application.state.session_factory, http=http
    )
    assert application.state.dispatcher.tick() == 1
    search_result = client.get(f"/v1/jobs/{search.json()['id']}", headers=auth).json()
    assert search_result["status"] == "COMPLETED"
    search_id = search_result["artifacts"][0]["id"]
    imported = client.post(
        url,
        headers=auth | {"Idempotency-Key": f"asset-import-{identifier}"},
        json=payload
        | {"operation": "import", "source_artifact_id": search_id, "candidate_id": "17"},
    )
    assert imported.status_code == 202
    process_asset_job(
        imported.json()["id"],
        settings,
        session_factory=application.state.session_factory,
        http=http,
    )
    assert application.state.dispatcher.tick() == 1
    assert (
        client.get(f"/v1/jobs/{imported.json()['id']}", headers=auth).json()["status"]
        == "COMPLETED"
    )
    assets = client.get(f"/v1/projects/{base['project_id']}/assets", headers=auth).json()
    assert len(assets) == 1 and assets[0]["metadata"]["kind"] == "image"
    report = client.get(base["ai_edit"]["content_url"], headers=auth).json()
    old_content = client.get(base["artifacts"][-1]["content_url"], headers=auth).content
    omitted = [
        i
        for i, d in enumerate(report["proposal"]["timeline"])
        if d["action"]["type"] in {"zoom", "pause_removal"}
    ]
    start = base["document"]["start_us"] + 500_000
    ai_body = {
        "expected_revision": base["revision"],
        "options": report["options"],
        "source_plan_id": base["ai_edit"]["plan_artifact_id"],
        "disabled_decisions": omitted,
        "visual_assets": [
            {"artifact_id": assets[0]["id"], "start_us": start, "end_us": start + 2_000_000}
        ],
    }
    edited = client.post(
        f"/v1/clips/{base['id']}/ai-edits",
        headers=auth | {"Idempotency-Key": f"manual-ai-{identifier}"},
        json=ai_body,
    )
    assert edited.status_code == 202 and application.state.dispatcher.tick() == 1
    completed = terminal(client, auth, edited.json()["id"], process)
    assert completed["status"] == "COMPLETED", completed.get("error")
    updated = client.get(f"/v1/clips/{base['id']}", headers=auth).json()
    assert updated["revision"] == base["revision"] + 1
    result = client.get(updated["ai_edit"]["content_url"], headers=auth).json()
    assert result["compilation"]["executed"] and len(result["compilation"]["visuals"]) == 1
    assert result["compilation"]["visuals"][0]["artifact_id"] == assets[0]["id"]
    assert all(
        {"decision": i, "code": "DISABLED_BY_USER"} in result["compilation"]["skipped_decisions"]
        for i in omitted
    )
    output = tmp_path / "cached-visual-manual.mp4"
    output.write_bytes(client.get(updated["artifacts"][0]["content_url"], headers=auth).content)
    metadata = MediaProbe(runner).inspect(output)
    assert (
        metadata["audio_codec"] == "aac"
        and metadata["width"] == 1080
        and metadata["height"] == 1920
    )
    runner.decode(output)
    replay = client.post(
        f"/v1/clips/{base['id']}/renders?revision={updated['revision']}",
        headers=auth | {"Idempotency-Key": f"cached-replay-{identifier}"},
    )
    assert replay.status_code == 202 and application.state.dispatcher.tick() == 1
    assert terminal(client, auth, replay.json()["id"], process)["status"] == "COMPLETED"
    assert client.get(base["artifacts"][-1]["content_url"], headers=auth).content == old_content
