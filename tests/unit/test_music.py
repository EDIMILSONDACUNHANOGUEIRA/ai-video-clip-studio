"""Authorization, isolation, immutable uploads and editor asset references."""

import io
import wave
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.models import MusicAsset, Project, User
from backend.schemas.api import RevisionDocument
from workers.rendering.media import MediaError
from workers.rendering.music import validate_music_label


@pytest.fixture
def wave_bytes():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * 800)
    return stream.getvalue()


@pytest.fixture
def music_probe(monkeypatch):
    monkeypatch.setattr(
        "workers.tasks.music.inspect_music",
        lambda path, runner: {
            "duration_us": 50_000,
            "audio_stream_index": 0,
            "start_us": 0,
            "codec": "pcm_s16le",
            "sample_rate": 16000,
            "channels": 1,
            "format_name": "wav",
        },
    )


def upload(client, auth, project_id, payload, **kwargs):
    return client.post(
        f"/v1/projects/{project_id}/music-assets",
        headers=auth,
        files={
            "file": (kwargs.get("name", "fictitious.wav"), payload, kwargs.get("mime", "audio/wav"))
        },
        data={"authorized": kwargs.get("authorized", "true")},
    )


def test_upload_music_is_authorized_private_and_write_once(
    client, auth, project_id, application, wave_bytes, music_probe
):
    assert upload(client, {}, project_id, wave_bytes).status_code == 401
    assert upload(client, auth, project_id, wave_bytes, authorized="false").status_code == 422
    response = upload(client, auth, project_id, wave_bytes)
    assert response.status_code == 201
    asset = response.json()
    assert asset["status"] == "READY" and asset["authorization_declared"] is True
    assert {"storage_key", "checksum", "media_metadata"}.isdisjoint(asset)
    assert client.get(asset["content_url"]).status_code == 401
    partial = client.get(asset["content_url"], headers=auth | {"Range": "bytes=0-11"})
    assert partial.status_code == 206 and partial.content == wave_bytes[:12]
    assert client.get(asset["content_url"], headers=auth).content == wave_bytes
    second = upload(client, auth, project_id, wave_bytes).json()
    assert second["id"] != asset["id"]
    assert client.get(asset["content_url"], headers=auth).content == wave_bytes
    with application.state.session_factory() as session:
        rows = session.scalars(select(MusicAsset)).all()
        assert len({r.storage_key for r in rows}) == 2
        assert all("fictitious" not in r.storage_key for r in rows)


@pytest.mark.parametrize(
    "change", [{"name": "../f.wav"}, {"name": "f.exe"}, {"mime": "text/plain"}]
)
def test_labels_rejected_before_object_creation(
    client, auth, project_id, wave_bytes, application, change
):
    assert upload(client, auth, project_id, wave_bytes, **change).status_code in {400, 415}
    with application.state.session_factory() as session:
        assert session.scalar(select(MusicAsset)) is None


def test_bad_decode_stays_failed_and_preserves_upload(
    client, auth, project_id, application, wave_bytes, monkeypatch
):
    def invalid(path, runner):
        raise MediaError("INVALID_MUSIC", "Áudio inválido.")

    monkeypatch.setattr("workers.tasks.music.inspect_music", invalid)
    assert upload(client, auth, project_id, wave_bytes).status_code == 422
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()
    assert listed[0]["status"] == "FAILED" and listed[0]["content_url"] is None
    with application.state.session_factory() as session:
        row = session.scalar(select(MusicAsset))
        assert row.bytes == len(wave_bytes) and row.checksum != "0" * 64
        assert application.state.storage.resolve(row.storage_key).read_bytes() == wave_bytes
        url = f"/v1/music-assets/{row.id}/content"
    assert client.get(url, headers=auth).status_code == 409


def test_foreign_project_and_asset_are_hidden(client, auth, application, wave_bytes, music_probe):
    with application.state.session_factory.begin() as session:
        owner = User(local_code=f"fictitious:{uuid4()}")
        session.add(owner)
        session.flush()
        project = Project(user_id=owner.id, title="Other fictitious project")
        session.add(project)
        session.flush()
        identifier = project.id
        asset = MusicAsset(
            project_id=identifier,
            storage_key=f"music/{uuid4().hex}.wav",
            checksum="a" * 64,
            bytes=1,
            mime_type="audio/wav",
            original_name="f.wav",
            status="READY",
            duration_us=50_000,
            media_metadata={"authorization_declared": True},
        )
        session.add(asset)
        session.flush()
        asset_id = asset.id
    assert upload(client, auth, identifier, wave_bytes).status_code == 404
    assert client.get(f"/v1/projects/{identifier}/music-assets", headers=auth).status_code == 404
    assert client.get(f"/v1/music-assets/{asset_id}/content", headers=auth).status_code == 404


def test_music_quota_and_size(client, auth, project_id, application, wave_bytes, music_probe):
    assert upload(client, auth, project_id, wave_bytes + b"x" * 4096).status_code == 413
    with application.state.session_factory.begin() as session:
        for _ in range(19):
            session.add(
                MusicAsset(
                    project_id=UUID(project_id),
                    storage_key=f"music/{uuid4().hex}.wav",
                    checksum="0" * 64,
                    bytes=0,
                    mime_type="audio/wav",
                    original_name="f.wav",
                    status="FAILED",
                    media_metadata={},
                )
            )
    assert upload(client, auth, project_id, wave_bytes).status_code == 429


@pytest.mark.parametrize(
    "change",
    [
        {"music_volume": float("nan")},
        {"music_volume": 1.1},
        {"music_offset_us": -1},
        {"music_offset_us": True},
        {"music_offset_us": 600_000_000},
        {"remove_silence": "false"},
        {"silence_min_us": 299_999},
        {"silence_padding_us": 49_999},
        {"music_ducking": 1},
    ],
)
def test_revision_controls_are_bounded(change):
    with pytest.raises(ValidationError):
        RevisionDocument(expected_revision=1, start_us=0, end_us=15_000_000, **change)


def test_old_revision_defaults_do_not_enable_edits():
    doc = RevisionDocument(expected_revision=1, start_us=0, end_us=15_000_000)
    assert doc.remove_silence is False and doc.music_asset_id is None


def test_music_stream_limit_and_auth_before_body(application, settings, project_id):
    from test_request_guard import _raw_request, _token_headers

    status, _, received = _raw_request(
        application,
        path=f"/v1/projects/{project_id}/music-assets",
        headers=[(b"host", b"testserver")],
        forbidden_receive=True,
    )
    assert status == 401 and received == 0
    boundary = b"fictitious-music-boundary"
    payload = (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="authorized"\r\n\r\ntrue\r\n'
    )
    payload += (
        b"--"
        + boundary
        + b'\r\nContent-Disposition: form-data; name="file"; filename="fixture.wav"\r\nContent-Type: audio/wav\r\n\r\n'
    )
    payload += b"x" * (settings.max_upload_bytes + 65537) + b"\r\n--" + boundary + b"--\r\n"
    chunks = [payload[i : i + 8192] for i in range(0, len(payload), 8192)]
    headers = _token_headers(settings) + [
        (b"content-type", b"multipart/form-data; boundary=" + boundary),
        (b"transfer-encoding", b"chunked"),
    ]
    status, _, received = _raw_request(
        application,
        path=f"/v1/projects/{project_id}/music-assets",
        headers=headers,
        body_chunks=chunks,
    )
    assert status == 413 and received > 1


def test_mp3_signature_and_label_do_not_accept_playlists():
    assert validate_music_label("f.mp3", "audio/mpeg", b"\xff\xfb\x90\0") == ".mp3"
    with pytest.raises(MediaError):
        validate_music_label("f.mp3", "audio/mpeg", b"#EXTM3U\nhttps://f.invalid")


def test_revision_rejects_foreign_or_invalid_music_without_advancing_version(
    client, auth, project_id, application, mp4_header, wave_bytes, music_probe
):
    from test_editorial import seeded

    from backend.services.editorial import publish_editorial

    job, claim, data, artifact, clip_id, _ = seeded(
        client, auth, project_id, mp4_header, application
    )
    assert application.state.jobs.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"duration_us": 30_000_000},
        publish=lambda s, j: publish_editorial(s, j, data),
    )
    original = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
    asset = upload(client, auth, project_id, wave_bytes).json()
    other_project = client.post(
        "/v1/projects", headers=auth, json={"title": "Other fixture"}
    ).json()["id"]
    other_asset = upload(client, auth, other_project, wave_bytes).json()
    body = original["document"] | {"expected_revision": 1, "music_asset_id": other_asset["id"]}
    assert client.patch(f"/v1/clips/{clip_id}", headers=auth, json=body).status_code == 404
    body["music_asset_id"], body["music_offset_us"] = asset["id"], asset["duration_us"]
    assert client.patch(f"/v1/clips/{clip_id}", headers=auth, json=body).status_code == 422
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == original
    body["music_offset_us"], body["remove_silence"] = 0, True
    response = client.patch(f"/v1/clips/{clip_id}", headers=auth, json=body)
    assert response.status_code == 200 and response.json()["revision"] == 2
    assert response.json()["document"]["music_asset_id"] == asset["id"]
    assert client.get(f"/v1/clips/{clip_id}/revisions/1", headers=auth).json() == original
