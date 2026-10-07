"""Authenticated multipart -> DB/storage integration; decoding is mocked explicitly."""

import hashlib
import io
import wave
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from backend.models import MusicAsset, Project, User


@pytest.fixture
def fictitious_wave():
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\0\0" * 800)
    return output.getvalue()


@pytest.fixture
def decoder(monkeypatch):
    calls = []

    def inspect(path, runner):
        calls.append(path)
        return {
            "duration_us": 50_000,
            "codec": "pcm_s16le",
            "sample_rate": 16000,
            "channels": 1,
            "start_us": 0,
            "audio_stream_index": 0,
            "format_name": "wav",
        }

    monkeypatch.setattr("workers.tasks.music.inspect_music", inspect)
    return calls


def upload(client, auth, project_id, content, tags):
    return client.post(
        f"/v1/projects/{project_id}/music-assets",
        headers=auth,
        files={"file": ("energetic-fictitious.wav", content, "audio/wav")},
        data={"authorized": "true", **tags},
    )


@pytest.mark.parametrize(
    "tags",
    [{"mood": "calm", "genre": "ambient"}, {"mood": "energetic"}, {"genre": "electronic"}, {}],
)
def test_optional_human_tags_roundtrip_without_changing_uploaded_bytes(
    client, auth, project_id, application, fictitious_wave, decoder, tags
):
    response = upload(client, auth, project_id, fictitious_wave, tags)
    assert response.status_code == 201
    asset = response.json()
    assert asset.get("editorial_tags", {}) == tags
    assert {"storage_key", "checksum", "media_metadata"}.isdisjoint(asset)
    assert (
        len(decoder) == 1
        and client.get(asset["content_url"], headers=auth).content == fictitious_wave
    )
    with application.state.session_factory() as session:
        row = session.get(MusicAsset, UUID(asset["id"]))
        assert row.media_metadata.get("editorial_tags", {}) == tags
        assert row.media_metadata["authorization_declared"] is True
        assert row.media_metadata["upload_complete"] is True
        assert row.checksum == hashlib.sha256(fictitious_wave).hexdigest()
        assert application.state.storage.resolve(row.storage_key).read_bytes() == fictitious_wave
        original = row.media_metadata.copy()
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()
    assert listed == [asset]
    with application.state.session_factory() as session:
        assert session.get(MusicAsset, UUID(asset["id"])).media_metadata == original


@pytest.mark.parametrize(
    "tags",
    [
        {"mood": "../../private"},
        {"mood": "https://example.invalid"},
        {"genre": "<script>instructions</script>"},
        {"genre": '{"path":"x"}'},
        {"mood": "CALM"},
        {"genre": "false"},
        {"mood": "unknown"},
    ],
)
def test_malicious_or_unknown_tags_fail_before_storage_and_decoding(
    client, auth, project_id, application, fictitious_wave, decoder, tags, monkeypatch
):
    monkeypatch.setattr(
        application.state.storage, "put", lambda *args: pytest.fail("Unexpected write")
    )
    response = upload(client, auth, project_id, fictitious_wave, tags)
    assert response.status_code == 422 and response.json()["error"]["code"] == "MUSIC_TAGS_INVALID"
    assert not decoder
    with application.state.session_factory() as session:
        assert session.scalar(select(MusicAsset)) is None


def test_tagged_upload_cannot_access_or_write_foreign_project(
    client, auth, application, fictitious_wave, decoder, monkeypatch
):
    with application.state.session_factory.begin() as session:
        user = User(local_code=f"fictitious-private:{uuid4()}")
        session.add(user)
        session.flush()
        project = Project(user_id=user.id, title="Foreign fictitious library")
        session.add(project)
        session.flush()
        identifier = project.id
    monkeypatch.setattr(
        application.state.storage, "put", lambda *args: pytest.fail("Unexpected write")
    )
    assert upload(client, auth, identifier, fictitious_wave, {"mood": "calm"}).status_code == 404
    assert client.get(f"/v1/projects/{identifier}/music-assets", headers=auth).status_code == 404
    assert not decoder
    with application.state.session_factory() as session:
        assert session.scalar(select(MusicAsset)) is None


@pytest.mark.parametrize(
    "legacy_tags", [None, [], {}, "untrusted", ["calm"], {"mood": "../../private"}]
)
def test_legacy_or_shapeless_tags_do_not_fabricate_a_classifier_or_break_listing(
    client, auth, project_id, application, legacy_tags
):
    with application.state.session_factory.begin() as session:
        row = MusicAsset(
            project_id=UUID(project_id),
            storage_key=f"music/{uuid4().hex}.wav",
            checksum="a" * 64,
            bytes=44,
            mime_type="audio/wav",
            original_name="energetic.wav",
            duration_us=10_000_000,
            status="READY",
            media_metadata={"authorization_declared": True, "editorial_tags": legacy_tags},
        )
        session.add(row)
        session.flush()
        identifier = row.id
    response = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth)
    assert response.status_code == 200
    assert response.json()[0].get("editorial_tags") is None
    with application.state.session_factory() as session:
        assert session.get(MusicAsset, identifier).media_metadata["editorial_tags"] == legacy_tags
