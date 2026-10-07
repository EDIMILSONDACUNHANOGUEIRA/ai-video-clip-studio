import asyncio
import time
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.models import MediaArtifact, ProcessingJob, Project, User, Video, utcnow
from backend.services.ai_runtime import director_configuration, director_observation


def report(*, provider="ollama", model="fixture-local:latest", status="applied", warnings=None):
    return {
        "director_runtime": {
            "provider": provider,
            "model": model,
            "llm_status": status,
            "visual_mode": "selected_frames" if status == "applied" else "text_features",
        },
        "proposal": {"warnings": warnings or []},
    }


def add_plan(application, *, owner=None, summary=None, created_at=None, job_status="COMPLETED"):
    owner = owner or application.state.settings.local_user_id
    project, video, job, artifact = uuid4(), uuid4(), uuid4(), uuid4()
    with application.state.session_factory.begin() as session:
        if session.get(User, owner) is None:
            session.add(User(id=owner, local_code=f"fixture:{owner}"))
            session.flush()
        session.add(Project(id=project, user_id=owner, title="Projeto fictício"))
        session.flush()
        session.add(
            Video(
                id=video,
                project_id=project,
                storage_key=f"sources/{video.hex}.mp4",
                checksum="0" * 64,
                bytes=16,
                mime_type="video/mp4",
                original_name="fixture.mp4",
                status="READY",
                media_metadata={},
            )
        )
        session.flush()
        session.add(
            ProcessingJob(
                id=job,
                project_id=project,
                video_id=video,
                owner_id=owner,
                idempotency_key=f"fixture-{job.hex}",
                payload_hash="0" * 64,
                status=job_status,
                configuration={"pipeline": "render"},
            )
        )
        session.flush()
        session.add(
            MediaArtifact(
                id=artifact,
                project_id=project,
                job_id=job,
                kind="AI_EDIT_PLAN",
                storage_key=f"artifacts/{artifact.hex}.json",
                checksum="0" * 64,
                bytes=16,
                mime_type="application/json",
                metadata_json={"director_runtime_summary": summary} if summary is not None else {},
                created_at=created_at or utcnow(),
            )
        )
    return artifact


def test_runtime_requires_auth_and_is_not_public_health(client):
    response = client.get("/v1/ai-editor/runtime")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"
    assert "director" not in response.text


def test_rules_only_runtime_makes_no_network_or_storage_requests(client, auth, monkeypatch):
    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **k: pytest.fail("No LLM probe expected"))
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["director"] == {
        "provider": "deterministic",
        "model": None,
        "configuration_status": "rules_only",
        "inference_enabled": False,
        "service_status": "not_checked",
        "service_check_scope": "worker",
        "fallback_mode": "deterministic_rules",
    }
    assert body["last_completed_edit"] is None and body["last_observation_status"] == "none"


def test_disabled_editor_does_not_claim_unused_ollama_configuration(client, auth, settings):
    settings.ai_editor_enabled = False
    settings.director_ollama_enabled = True
    settings.director_ollama_model = "fixture-local"
    settings.ollama_url = "https://private.invalid/path?secret=fixture"
    body = client.get("/v1/ai-editor/runtime", headers=auth).json()
    assert body["editor_enabled"] is False
    assert body["director"]["configuration_status"] == "disabled"
    assert body["director"]["provider"] == "deterministic"
    assert body["director"]["model"] is None
    assert "private.invalid" not in str(body)


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"llm_provider": "ollama"}, "model_missing"),
        ({"llm_provider": "ollama", "llm_model": "fixture-local:latest"}, "configured"),
        ({"director_ollama_enabled": True, "director_ollama_model": "fixture-local"}, "configured"),
        (
            {
                "llm_provider": "ollama",
                "llm_model": "fixture-local",
                "ollama_url": "https://private.invalid",
            },
            "external_blocked",
        ),
        (
            {"llm_provider": "ollama", "ollama_url": "http://127.0.0.1/private?secret=fixture"},
            "configuration_invalid",
        ),
        ({"llm_provider": "ollama", "llm_model": "https://private.invalid/model"}, "model_invalid"),
        ({"llm_provider": "ollama", "llm_model": "fixture-cloud"}, "cloud_disabled"),
        ({"llm_provider": "openai_compatible", "llm_model": "fixture-compatible"}, "configured"),
    ],
)
def test_configuration_states_are_not_installation_claims(
    client, auth, settings, changes, expected, monkeypatch
):
    for name, value in changes.items():
        setattr(settings, name, value)
    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **k: pytest.fail("No API loopback probe"))
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert response.status_code == 200
    director = response.json()["director"]
    assert director["configuration_status"] == expected
    assert director["inference_enabled"] is (expected == "configured")
    assert director["service_status"] == "not_checked"
    assert "private.invalid" not in response.text and "secret=fixture" not in response.text
    assert settings.local_api_token.get_secret_value() not in response.text
    assert settings.session_secret.get_secret_value() not in response.text


def test_independent_director_overrides_scoring_provider_without_mutating_it(settings):
    settings.llm_provider, settings.llm_model = "openai_compatible", "fixture-scoring"
    settings.director_ollama_enabled, settings.director_ollama_model = True, "fixture-director"
    result = director_configuration(settings)
    assert result.provider == "ollama" and result.model == "fixture-director"
    assert settings.llm_provider == "openai_compatible" and settings.llm_model == "fixture-scoring"


@pytest.mark.parametrize("status", ["disabled", "fallback", "applied"])
def test_last_completed_edit_is_worker_evidence_even_when_current_config_rules_only(
    client, auth, application, status
):
    observation = director_observation(
        report(
            status=status,
            warnings=["LLM_TIMEOUT", "LLM_TIMEOUT", "private transcript", "LLM_SECRET_FIXTURE"],
        )
    )
    add_plan(application, summary=observation)
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    body = response.json()
    assert body["director"]["configuration_status"] == "rules_only"
    assert body["director"]["service_status"] == "not_checked"
    assert body["last_observation_status"] == "available"
    observed = body["last_completed_edit"]
    assert observed["source"] == "last_completed_edit" and observed["observed_at"]
    assert observed["llm_status"] == status and observed["provider"] == "ollama"
    assert observed["warnings"] == ["LLM_TIMEOUT"]
    assert "private transcript" not in response.text and "LLM_SECRET_FIXTURE" not in response.text


def test_last_observation_is_owner_filtered_and_completed_only(client, auth, application):
    own = director_observation(report(status="fallback"))
    add_plan(application, summary=own, created_at=utcnow() - timedelta(minutes=2))
    add_plan(
        application,
        owner=uuid4(),
        summary=director_observation(report(model="other-owner-private")),
    )
    add_plan(
        application,
        summary=director_observation(report(model="unfinished-private")),
        job_status="RENDERING",
    )
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert response.json()["last_completed_edit"]["llm_status"] == "fallback"
    assert "other-owner-private" not in response.text and "unfinished-private" not in response.text


def test_old_latest_plan_does_not_invent_or_borrow_runtime_evidence(client, auth, application):
    add_plan(
        application,
        summary=director_observation(report()),
        created_at=utcnow() - timedelta(minutes=2),
    )
    add_plan(application)
    body = client.get("/v1/ai-editor/runtime", headers=auth).json()
    assert body["last_completed_edit"] is None and body["last_observation_status"] == "none"


@pytest.mark.parametrize(
    "bad",
    [
        {
            "provider": "https://private.invalid",
            "model": "fixture",
            "llm_status": "applied",
            "visual_mode": "text_features",
        },
        {
            "provider": "ollama",
            "model": "https://private.invalid",
            "llm_status": "applied",
            "visual_mode": "text_features",
        },
        {
            "provider": "deterministic",
            "model": "fixture",
            "llm_status": "applied",
            "visual_mode": "text_features",
        },
        {
            "provider": "ollama",
            "model": "fixture",
            "llm_status": "private status",
            "visual_mode": "text_features",
        },
    ],
)
def test_corrupt_provenance_is_not_exposed(client, auth, application, bad):
    add_plan(application, summary=bad)
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert response.status_code == 200 and response.json()["last_completed_edit"] is None
    assert "private.invalid" not in response.text and "private status" not in response.text


def test_deterministic_observation_keeps_model_absent_and_drops_unsafe_strings():
    result = director_observation(
        report(provider="deterministic", model="fixture-unused", status="disabled")
    )
    assert result["model"] is None and result["llm_status"] == "disabled"
    result = director_observation(report(model="https://private.invalid", status="fallback"))
    assert result["model"] is None and result["llm_status"] == "fallback"


def test_slow_optional_evidence_read_is_bounded_and_not_mistaken_for_ollama_failure(
    client, auth, monkeypatch
):
    async def slow_read(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr("backend.api.runtime.asyncio.to_thread", slow_read)
    started = time.monotonic()
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert time.monotonic() - started < 3
    assert response.status_code == 200
    assert response.json()["last_observation_status"] == "unavailable"
    assert response.json()["director"]["service_status"] == "not_checked"


def test_runtime_accepts_signed_session_but_rejects_foreign_origin(client, settings):
    assert (
        client.post(
            "/v1/auth/session", json={"token": settings.local_api_token.get_secret_value()}
        ).status_code
        == 200
    )
    assert client.get("/v1/ai-editor/runtime").status_code == 200
    assert (
        client.get(
            "/v1/ai-editor/runtime", headers={"Origin": "https://untrusted.invalid"}
        ).status_code
        == 403
    )


def test_optional_database_failure_does_not_expose_dsn_or_claim_service_failure(
    client, auth, monkeypatch
):
    def unavailable(*args, **kwargs):
        raise SQLAlchemyError("postgresql://fixture-private:fixture-secret@private.invalid/studio")

    monkeypatch.setattr(Session, "execute", unavailable)
    response = client.get("/v1/ai-editor/runtime", headers=auth)
    assert response.status_code == 200
    assert response.json()["last_observation_status"] == "unavailable"
    assert response.json()["director"]["service_status"] == "not_checked"
    assert "fixture-private" not in response.text and "fixture-secret" not in response.text
