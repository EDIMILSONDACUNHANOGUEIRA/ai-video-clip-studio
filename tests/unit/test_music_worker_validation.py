"""Music validation runs on the cpu-light worker; the API only stores, submits and waits."""

import ast
import io
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.models import MusicAsset, Project
from backend.services import music_validation
from backend.services.music_validation import QueuedMusicValidation, signal_key
from workers.tasks.music import MusicValidationRequest, validate_music_asset

METADATA = {"duration_us": 50_000, "audio_stream_index": 0, "start_us": 0, "codec": "pcm_s16le",
            "sample_rate": 16000, "channels": 1, "format_name": "wav"}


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
def probe(monkeypatch):
    calls = []

    def inspect(path, runner):
        calls.append(Path(path).read_bytes())
        return dict(METADATA)

    monkeypatch.setattr("workers.tasks.music.inspect_music", inspect)
    return calls


class Deferred:
    """A worker that has not picked the message up yet."""

    def __init__(self, fail=False):
        self.fail, self.submitted = fail, []

    def submit(self, asset_id):
        if self.fail:
            raise ConnectionError("broker unavailable")
        self.submitted.append(asset_id)

    def wait(self, asset_id, timeout):
        return False


def upload(client, auth, project_id, payload, **data):
    return client.post(f"/v1/projects/{project_id}/music-assets", headers=auth,
                       files={"file": ("fictitious.wav", payload, "audio/wav")},
                       data={"authorized": "true", **data})


def run_worker(application, asset_id, **kwargs):
    state = application.state
    return validate_music_asset(asset_id, state.settings, session_factory=state.session_factory,
                                storage=state.storage, notify=lambda *_args: None, **kwargs)


def test_pending_upload_is_validated_later_by_the_worker(client, auth, project_id, application, wave_bytes, probe):
    deferred = application.state.music_validation = Deferred()
    response = upload(client, auth, project_id, wave_bytes, mood="calm")
    assert response.status_code == 201
    pending = response.json()
    assert pending["status"] == "QUARANTINED" and pending["content_url"] is None and probe == []
    assert [str(i) for i in deferred.submitted] == [pending["id"]]
    assert run_worker(application, pending["id"]) == "READY"
    assert probe == [wave_bytes]  # the worker read exactly the uploaded bytes
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()[0]
    assert listed["status"] == "READY" and listed["duration_us"] == 50_000
    assert listed["editorial_tags"] == {"mood": "calm"} and listed["authorization_declared"] is True
    # A redelivered message never re-decides an asset.
    assert run_worker(application, pending["id"]) is None and len(probe) == 1


def test_unavailable_broker_fails_the_upload_without_probing(client, auth, project_id, application, wave_bytes, probe):
    application.state.music_validation = Deferred(fail=True)
    response = upload(client, auth, project_id, wave_bytes)
    assert response.status_code == 503 and response.json()["error"]["code"] == "MUSIC_VALIDATION_UNAVAILABLE"
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()[0]
    assert listed["status"] == "FAILED" and probe == []


def test_changed_object_is_rejected_by_integrity_check(client, auth, project_id, application, wave_bytes, probe):
    application.state.music_validation = Deferred()
    asset_id = upload(client, auth, project_id, wave_bytes).json()["id"]
    with application.state.session_factory.begin() as session:
        session.get(MusicAsset, __import__("uuid").UUID(asset_id)).checksum = "f" * 64
    assert run_worker(application, asset_id) == "FAILED" and probe == []
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()[0]
    assert listed["error_code"] == "MUSIC_INTEGRITY"


def test_worker_leaves_deleted_or_pending_deletion_projects_untouched(client, auth, project_id, application, wave_bytes, probe):
    application.state.music_validation = Deferred()
    asset_id = upload(client, auth, project_id, wave_bytes).json()["id"]
    with application.state.session_factory.begin() as session:
        project = session.scalar(select(Project))
        project.config = {**project.config, "deletion_pending": True}
    assert run_worker(application, asset_id) is None
    with application.state.session_factory() as session:
        assert session.scalar(select(MusicAsset)).status == "QUARANTINED"
    assert run_worker(application, uuid4()) is None


def test_failed_decode_keeps_the_worker_message_for_the_api(client, auth, project_id, application, wave_bytes, monkeypatch):
    from workers.rendering.media import MediaError

    def invalid(path, runner):
        raise MediaError("INVALID_MUSIC", "O codec de áudio não é permitido.")

    monkeypatch.setattr("workers.tasks.music.inspect_music", invalid)
    response = upload(client, auth, project_id, wave_bytes)
    assert response.status_code == 422
    assert response.json()["error"] == {"code": "INVALID_MUSIC", "message": "O codec de áudio não é permitido."}


def test_expired_pending_validation_is_reported_as_failed(client, auth, project_id, application, wave_bytes):
    application.state.music_validation = Deferred()
    upload(client, auth, project_id, wave_bytes)
    with application.state.session_factory.begin() as session:
        session.scalar(select(MusicAsset)).created_at = datetime.now(UTC) - timedelta(hours=1)
    listed = client.get(f"/v1/projects/{project_id}/music-assets", headers=auth).json()[0]
    assert listed["status"] == "FAILED" and listed["error_code"] == "MUSIC_VALIDATION_TIMEOUT"


def test_queued_validation_publishes_an_expiring_typed_message_and_waits_on_the_signal(settings):
    sent = []
    queue = QueuedMusicValidation(settings, sender=lambda name, payload, **kw: sent.append((name, payload, kw)),
                                  redis_factory=lambda *a, **k: FakeRedis(pushed=[b"1"]))
    asset_id = uuid4()
    queue.submit(asset_id)
    assert sent == [("studio.music_validation", {"asset_id": str(asset_id)}, {"expires_seconds": 1800})]
    assert MusicValidationRequest.model_validate(sent[0][1]).asset_id == asset_id
    with pytest.raises(ValueError):
        MusicValidationRequest.model_validate({"asset_id": str(asset_id), "path": "/etc/passwd"})
    assert queue.wait(asset_id, 3) is True
    assert QueuedMusicValidation(settings, redis_factory=lambda *a, **k: FakeRedis()).wait(asset_id, 1) is False
    assert QueuedMusicValidation(settings, redis_factory=broken).wait(asset_id, 1) is False
    assert queue.wait(asset_id, 0) is False


def test_worker_signal_is_bounded_and_best_effort(settings):
    client = FakeRedis()
    asset_id = uuid4()
    music_validation.signal_validated(settings, asset_id, redis_factory=lambda *a, **k: client)
    assert client.lists[signal_key(asset_id)] == ["1"] and client.ttl[signal_key(asset_id)] == 300
    music_validation.signal_validated(settings, asset_id, redis_factory=broken)  # never raises


def test_api_never_imports_media_probing():
    source = Path(__file__).resolve().parents[2] / "backend" / "api" / "music.py"
    names = {alias.name for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
             if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert not names & {"FFmpegRunner", "inspect_music", "MediaProbe", "inspect_rhythm"}


class FakeRedis:
    def __init__(self, pushed=None):
        self.pushed, self.lists, self.ttl = list(pushed or []), {}, {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def blpop(self, keys, timeout):
        assert isinstance(timeout, int) and timeout > 0
        return (keys[0], self.pushed.pop(0)) if self.pushed else None

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    def expire(self, key, seconds):
        self.ttl[key] = seconds


def broken(*_args, **_kwargs):
    raise ConnectionError("broker unavailable")
