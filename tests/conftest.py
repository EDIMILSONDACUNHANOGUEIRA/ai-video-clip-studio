import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.main import create_app
from backend.core.settings import Settings
from backend.models import Base


@pytest.fixture
def settings(tmp_path):
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        redis_url="redis://127.0.0.1:6379/15",
        local_api_token="fixture-only-token-with-no-production-use",
        session_secret="fixture-only-secret-with-no-production-use",
        local_user_id=uuid4(),
        storage_root=tmp_path / "media",
        allowed_hosts=["testserver"],
        allowed_origins=["http://testserver"],
        dispatcher_enabled=False,
        test_mode=True,
        max_upload_bytes=4096,
        job_lease_seconds=10,
        media_timeout_seconds=30,
        _env_file=None,
    )


class InlineMusicValidation:
    """The cpu-light worker's music validation, run in-process (unit tests have no worker)."""

    def __init__(self, application):
        self.application = application

    def submit(self, asset_id):
        from workers.tasks.music import validate_music_asset

        state = self.application.state
        validate_music_asset(
            asset_id, state.settings, session_factory=state.session_factory,
            storage=state.storage, notify=lambda *_args: None,
        )

    def wait(self, asset_id, timeout):
        return True


@pytest.fixture
def inline_music_validation():
    return InlineMusicValidation


@pytest.fixture
def application(settings):
    app = create_app(settings, publisher=lambda job_id: None)
    app.state.music_validation = InlineMusicValidation(app)
    Base.metadata.create_all(app.state.engine)  # Unit tests only; real DB uses Alembic.
    return app


@pytest.fixture
def client(application):
    with TestClient(application) as client:
        yield client


@pytest.fixture
def auth(settings):
    return {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}


@pytest.fixture
def project_id(client, auth):
    response = client.post(
        "/v1/projects", json={"title": "Projeto fictício de teste"}, headers=auth
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def mp4_header():
    # Signature-only fixture tests upload/quarantine; it is not a valid decodable video.
    return b"\x00\x00\x00\x18ftypisom" + b"\x00" * 20


@pytest.fixture
def media_paths():
    ffmpeg = os.getenv("STUDIO_FFMPEG_PATH", "ffmpeg")
    ffprobe = os.getenv("STUDIO_FFPROBE_PATH", "ffprobe")
    return ffmpeg, ffprobe
