"""Fictitious provider responses, owned cache and lease recovery; no internet."""

import hashlib
import io
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_ai_edit_api import ready

from backend.models import JobStep, Video
from backend.schemas.assets import AssetJobRequest
from workers.assets.providers import ElevenLabsProvider, FreesoundProvider, PexelsProvider
from workers.assets.transport import AssetError, AssetHTTP, allowed_url
from workers.queue import create_celery, task_for_pipeline
from workers.tasks.assets import process_asset_job


class FakeHTTP:
    def __init__(self, data):
        self.data, self.calls = data, []

    def json(self, url, **options):
        self.calls.append((url, options))
        return self.data

    def request(self, url, **options):
        self.calls.append((url, options))
        return b"fictitious remote bytes"


def photo(identifier=17):
    return {
        "id": identifier,
        "photographer": "Fictitious author",
        "url": f"https://www.pexels.com/photo/example-{identifier}/",
        "src": {"large": "https://images.pexels.com/photos/17/photo.jpg"},
    }


def test_pexels_filters_and_search_never_uses_private_text():
    http = FakeHTTP({"photos": [photo(), photo(-1), photo(True)]})
    result = PexelsProvider("fixture-key", http).search("education", "image")
    assert len(result) == 1 and result[0]["author"] == "Fictitious author"
    url, options = http.calls[0]
    assert "books+learning" in url and "/v1/search?" in url
    assert options["headers"]["Authorization"] == "fixture-key"
    assert "fixture-key" not in json.dumps(result) and result[0]["license"] == "Pexels"


def test_video_uses_current_endpoint_and_only_bounded_files():
    row = {
        "id": 21,
        "duration": 7,
        "user": {"name": "Fictitious"},
        "url": "https://www.pexels.com/video/example-21/",
        "video_files": [
            {
                "width": 4000,
                "height": 3000,
                "file_type": "video/mp4",
                "link": "https://videos.pexels.com/video.mp4",
            },
            {
                "width": 640,
                "height": 720,
                "file_type": "video/mp4",
                "link": "https://videos.pexels.com/video-files/21.mp4",
            },
            {
                "width": 640,
                "height": 720,
                "file_type": "video/mp4",
                "link": "https://localhost/private.mp4",
            },
        ],
    }
    http = FakeHTTP({"videos": [row]})
    assert len(PexelsProvider("fixture", http).search("nature", "video")) == 1
    assert "/v1/videos/search?" in http.calls[0][0]


@pytest.mark.parametrize(
    "license,eligible",
    [
        ("https://creativecommons.org/publicdomain/zero/1.0/", True),
        ("https://creativecommons.org/licenses/by/4.0/", True),
        ("https://creativecommons.org/licenses/by/3.0/", True),
        ("https://creativecommons.org/licenses/by-nc/4.0/", False),
        ("https://example.invalid/license", False),
    ],
)
def test_freesound_only_eligible_previews(license, eligible):
    row = {
        "id": 22,
        "username": "Fictitious",
        "license": license,
        "duration": 0.5,
        "url": "https://freesound.org/people/fictitious/sounds/22/",
        "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/0/22-preview.mp3"},
    }
    http = FakeHTTP({"results": [row]})
    result = FreesoundProvider("fixture", http).search("click", "sound")
    assert bool(result) is eligible
    assert "/apiv2/search/?" in http.calls[0][0]
    assert http.calls[0][1]["headers"]["Authorization"] == "Token fixture"
    if result:
        assert result[0]["quality"] == "preview"


def test_paid_request_is_one_second_and_curated():
    http = FakeHTTP({})
    ElevenLabsProvider("fixture", http).generate("whoosh", 4096)
    url, options = http.calls[0]
    body = json.loads(options["body"])
    assert body["duration_seconds"] == 1.0 and "short whoosh" in body["text"]
    assert options["headers"]["xi-api-key"] == "fixture"
    assert "fixture" not in url and body["loop"] is False


@pytest.mark.parametrize(
    "url",
    [
        "http://images.pexels.com/test.png",
        "https://127.0.0.1/test.png",
        "https://images.pexels.com.evil.invalid/test.png",
        "https://images.pexels.com:444/test.png",
        "https://user:pass@images.pexels.com/test.png",
        "https://images.pexels.com/test.png#fragment",
        "file:///private",
    ],
)
def test_transport_denies_untrusted_destinations_before_dns(url, monkeypatch):
    def unexpected(*args):
        pytest.fail("DNS must not run for denied URLs")

    monkeypatch.setattr("workers.assets.transport.public_target", unexpected)
    assert not allowed_url(url, "pexels", "media")
    with pytest.raises(AssetError, match="ASSET_DESTINATION_DENIED"):
        AssetHTTP().request(url, provider="pexels", purpose="media")


def test_transport_pins_each_redirect_keeps_query_and_drops_credentials(monkeypatch):
    calls, targets = [], []

    class Response(io.BytesIO):
        def __init__(self, status, body, headers):
            super().__init__(body)
            self.status, self.headers = status, headers

        def getheader(self, key, default=None):
            return self.headers.get(key, default)

    responses = [
        Response(302, b"", {"Location": "https://images.pexels.com/final.png?size=large"}),
        Response(200, b"fixture", {}),
    ]

    class Connection:
        sock = None

        def __init__(self, host, address, timeout):
            assert address == ("public", host)

        def request(self, method, path, **kwargs):
            calls.append((method, path, kwargs))

        def getresponse(self):
            return responses.pop(0)

        def close(self):
            pass

    def target(url):
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        targets.append(parsed.hostname)
        return parsed.hostname, parsed.path, ("public", parsed.hostname)

    monkeypatch.setattr("workers.assets.transport.public_target", target)
    monkeypatch.setattr("workers.assets.transport.PinnedHTTPSConnection", Connection)
    assert (
        AssetHTTP().request(
            "https://images.pexels.com/original.png?size=small", provider="pexels", purpose="media"
        )
        == b"fixture"
    )
    assert targets == ["images.pexels.com", "images.pexels.com"]
    assert calls[0][1].endswith("?size=small") and calls[1][1].endswith("?size=large")
    assert calls[1][2]["headers"] == {"Accept-Encoding": "identity"}


@pytest.mark.parametrize(
    "status,headers,content,code",
    [
        (302, {"Location": "https://api.pexels.com/new"}, b"", "ASSET_REDIRECT_DENIED"),
        (429, {}, b"", "ASSET_RATE_LIMIT"),
        (401, {}, b"private error", "ASSET_PROVIDER_FAILED"),
        (200, {"Content-Length": "20"}, b"x", "ASSET_TOO_LARGE"),
        (200, {}, b"x" * 20, "ASSET_TOO_LARGE"),
        (200, {"Content-Encoding": "gzip"}, b"x", "ASSET_TOO_LARGE"),
    ],
)
def test_transport_bounded_sanitized_api_errors(status, headers, content, code, monkeypatch):
    class Response(io.BytesIO):
        def getheader(self, key, default=None):
            return headers.get(key, default)

    response = Response(content)
    response.status = status

    class Connection:
        sock = None

        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return response

        def close(self):
            pass

    monkeypatch.setattr(
        "workers.assets.transport.public_target", lambda url: ("api.pexels.com", "/v1/search", ())
    )
    monkeypatch.setattr("workers.assets.transport.PinnedHTTPSConnection", Connection)
    with pytest.raises(AssetError, match=code):
        AssetHTTP().request(
            "https://api.pexels.com/v1/search",
            provider="pexels",
            headers={"Authorization": "fixture-only"},
            max_bytes=10,
        )


def public_request(**changes):
    return {
        "provider": "pexels",
        "kind": "image",
        "topic": "education",
        "public_query_authorized": True,
        **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"public_query_authorized": False},
        {"topic": "private transcript"},
        {"url": "https://example.invalid"},
        {"provider": "freesound"},
        {"operation": "import"},
        {"operation": "generate"},
        {"paid_generation_authorized": True},
    ],
)
def test_schema_rejects_private_arbitrary_or_inconsistent_inputs(changes):
    with pytest.raises(ValueError):
        AssetJobRequest.model_validate(public_request(**changes))


def fake_normalizer(content, candidate, workspace, settings, **kwargs):
    path = workspace / "normalized.mp4"
    path.write_bytes(b"fictitious normalized bytes")
    return path, {k: v for k, v in candidate.items() if k != "download_url"} | {
        "duration_us": 4_000_000,
        "normalization": "asset-normalization-v1",
        "source_sha256": hashlib.sha256(content).hexdigest(),
        "authorization_declared": True,
    }


def fixture_clip(client, auth, project_id, mp4_header, application, settings):
    clip_id, before = ready(client, auth, project_id, mp4_header, application)
    settings.pexels_enabled, settings.pexels_api_key = True, "fixture-only-key"
    # Assignment doesn't run pydantic validation; use SecretStr as in production configuration.
    from pydantic import SecretStr

    settings.pexels_api_key = SecretStr("fixture-only-key")
    return clip_id, before


def enqueue(client, auth, clip_id, body, key):
    response = client.post(
        f"/v1/clips/{clip_id}/asset-jobs", headers=auth | {"Idempotency-Key": key}, json=body
    )
    assert response.status_code == 202, response.json()
    return response.json()


def test_owned_async_search_import_cache_and_video_are_preserved(
    client, auth, project_id, mp4_header, application, settings
):
    clip_id, before = fixture_clip(client, auth, project_id, mp4_header, application, settings)
    sessions, http = application.state.session_factory, FakeHTTP({"photos": [photo()]})
    search = enqueue(client, auth, clip_id, public_request(), "asset-search")
    assert enqueue(client, auth, clip_id, public_request(), "asset-search") == search
    process_asset_job(search["id"], settings, session_factory=sessions, http=http)
    search_job = client.get(f"/v1/jobs/{search['id']}", headers=auth).json()
    assert search_job["status"] == "COMPLETED"
    artifact_id = search_job["artifacts"][0]["id"]
    imported = public_request(operation="import", source_artifact_id=artifact_id, candidate_id="17")
    job = enqueue(client, auth, clip_id, imported, "asset-import")
    process_asset_job(
        job["id"], settings, session_factory=sessions, http=http, normalizer=fake_normalizer
    )
    assert client.get(f"/v1/jobs/{job['id']}", headers=auth).json()["status"] == "COMPLETED"
    assets = client.get(f"/v1/projects/{project_id}/assets", headers=auth).json()
    assert len(assets) == 1 and assets[0]["metadata"]["license"] == "Pexels"
    assert "download_url" not in assets[0]["metadata"]
    calls = len(http.calls)
    cached = enqueue(client, auth, clip_id, imported, "asset-cache")
    process_asset_job(
        cached["id"], settings, session_factory=sessions, http=http, normalizer=fake_normalizer
    )
    result = client.get(f"/v1/jobs/{cached['id']}", headers=auth).json()
    assert result["status"] == "COMPLETED" and result["artifacts"][0]["kind"] == "ASSET_RESULT"
    assert len(http.calls) == calls
    assert len(client.get(f"/v1/projects/{project_id}/assets", headers=auth).json()) == 1
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before
    with sessions() as session:
        assert session.get(Video, UUID(result["video_id"])).duration_us == 30_000_000
    assert client.get(f"/v1/projects/{uuid4()}/assets", headers=auth).status_code == 404
    assert client.get(f"/v1/projects/{project_id}/assets").status_code == 401


def test_disabled_unknown_owner_and_private_input_do_not_admit_jobs(
    client, auth, project_id, mp4_header, application, settings
):
    clip_id, _ = fixture_clip(client, auth, project_id, mp4_header, application, settings)
    url = f"/v1/clips/{clip_id}/asset-jobs"
    assert client.post(url, json=public_request()).status_code == 401
    assert (
        client.post(
            url,
            headers=auth | {"Idempotency-Key": "private"},
            json=public_request(topic="transcript text"),
        ).status_code
        == 422
    )
    assert (
        client.post(
            url,
            headers=auth | {"Idempotency-Key": "unknown"},
            json=public_request(
                operation="import", source_artifact_id=str(uuid4()), candidate_id="17"
            ),
        ).status_code
        == 404
    )
    settings.pexels_enabled = False
    assert (
        client.post(
            url, headers=auth | {"Idempotency-Key": "disabled"}, json=public_request()
        ).status_code
        == 409
    )


def test_paid_checkpoint_prevents_a_second_charge_after_recovery(
    client, auth, project_id, mp4_header, application, settings
):
    clip_id, before = fixture_clip(client, auth, project_id, mp4_header, application, settings)
    from pydantic import SecretStr

    settings.elevenlabs_enabled = settings.elevenlabs_license_confirmed = True
    settings.elevenlabs_api_key = SecretStr("fixture-key")
    body = {
        "operation": "generate",
        "provider": "elevenlabs",
        "kind": "sound",
        "topic": "click",
        "public_query_authorized": True,
        "paid_generation_authorized": True,
    }
    accepted = enqueue(client, auth, clip_id, body, "paid-job")
    sessions = application.state.session_factory
    with sessions.begin() as session:
        step = session.scalar(select(JobStep).where(JobStep.job_id == UUID(accepted["id"])))
        step.checkpoint = {"paid_request_started": True}
    http = FakeHTTP({})
    process_asset_job(accepted["id"], settings, session_factory=sessions, http=http)
    result = client.get(f"/v1/jobs/{accepted['id']}", headers=auth).json()
    assert result["status"] == "FAILED" and result["error"]["code"] == "ASSET_PAID_RESULT_UNCERTAIN"
    assert http.calls == []
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before


def test_external_tasks_have_egress_queue_and_keys_stay_out_of_api(settings):
    assert (
        task_for_pipeline("asset_search")
        == task_for_pipeline("asset_import")
        == task_for_pipeline("asset_generate")
        == "studio.assets"
    )
    assert create_celery(settings).conf.task_routes["studio.assets"] == {"queue": "io"}
    from pathlib import Path

    import yaml

    services = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    )["services"]
    for key in ("STUDIO_PEXELS_API_KEY", "STUDIO_FREESOUND_API_KEY", "STUDIO_ELEVENLABS_API_KEY"):
        assert key in services["download_worker"]["environment"]
        assert all(
            key not in services[name]["environment"]
            for name in ("api", "worker", "io_worker", "web")
        )


def test_quota_is_checked_again_at_atomic_publication(
    client, auth, project_id, mp4_header, application, settings
):
    clip_id, before = fixture_clip(client, auth, project_id, mp4_header, application, settings)
    settings.asset_cache_max_items = 1
    sessions, http = application.state.session_factory, FakeHTTP({"photos": [photo(17), photo(18)]})
    search = enqueue(client, auth, clip_id, public_request(), "quota-search")
    process_asset_job(search["id"], settings, session_factory=sessions, http=http)
    search_id = client.get(f"/v1/jobs/{search['id']}", headers=auth).json()["artifacts"][0]["id"]
    first = enqueue(
        client,
        auth,
        clip_id,
        public_request(operation="import", source_artifact_id=search_id, candidate_id="17"),
        "quota-first",
    )
    second = enqueue(
        client,
        auth,
        clip_id,
        public_request(operation="import", source_artifact_id=search_id, candidate_id="18"),
        "quota-second",
    )
    process_asset_job(
        first["id"], settings, session_factory=sessions, http=http, normalizer=fake_normalizer
    )
    process_asset_job(
        second["id"], settings, session_factory=sessions, http=http, normalizer=fake_normalizer
    )
    result = client.get(f"/v1/jobs/{second['id']}", headers=auth).json()
    assert result["status"] == "FAILED" and result["error"]["code"] == "ASSET_CACHE_QUOTA"
    assert len(client.get(f"/v1/projects/{project_id}/assets", headers=auth).json()) == 1
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before


def test_sound_payload_rejects_playlists_before_filesystem_or_ffmpeg(tmp_path, settings):
    from workers.assets.media import normalize_asset
    from workers.rendering.media import MediaError

    with pytest.raises(MediaError, match="incompatível"):
        normalize_asset(b"#EXTM3U\nfile:///private\n", {"kind": "sound"}, tmp_path, settings)
    assert list(tmp_path.iterdir()) == []
