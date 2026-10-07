from uuid import uuid4

from backend.models import Project, User


def upload(client, auth, project_id, data, name="fixture.mp4", mime="video/mp4", authorized="true"):
    return client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": (name, data, mime)},
        data={"authorized": authorized},
    )


def test_authentication_happens_before_body_parsing(client):
    response = client.post("/v1/projects", content=b"not json")
    assert response.status_code == 401


def test_project_options_and_upload_are_preserved(client, auth, project_id, mp4_header):
    video = upload(client, auth, project_id, mp4_header)
    assert video.status_code == 201
    assert video.json()["status"] == "QUARANTINED"
    assert video.json()["validation"] == "pending"
    assert "storage_key" not in video.json()
    listed = client.get(f"/v1/projects/{project_id}/videos", headers=auth)
    assert listed.json()[0]["id"] == video.json()["id"]


def test_authorization_and_media_validation(client, auth, project_id, mp4_header):
    assert upload(client, auth, project_id, mp4_header, authorized="false").status_code == 422
    assert upload(client, auth, project_id, mp4_header, name="../fixture.mp4").status_code == 400
    assert upload(client, auth, project_id, mp4_header, name="program.exe").status_code == 415
    assert upload(client, auth, project_id, b"MZexecutable").status_code == 415
    assert upload(client, auth, project_id, mp4_header, mime="text/plain").status_code == 415


def test_oversized_upload_is_failed_and_cannot_be_processed(client, auth, project_id, mp4_header):
    response = upload(client, auth, project_id, mp4_header + b"x" * 4096)
    assert response.status_code == 413
    video = client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()[0]
    assert video["status"] == "FAILED"
    result = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        json={"video_id": video["id"]},
        headers=auth | {"Idempotency-Key": "rejected-upload"},
    )
    assert result.status_code == 409


def test_generation_is_queued_and_idempotent(client, auth, project_id, mp4_header):
    video = upload(client, auth, project_id, mp4_header).json()
    route = f"/v1/projects/{project_id}/processing-jobs"
    headers = auth | {"Idempotency-Key": "fixture-create-1"}
    first = client.post(route, json={"video_id": video["id"]}, headers=headers)
    second = client.post(route, json={"video_id": video["id"]}, headers=headers)
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["status"] == "PENDING"
    assert first.json()["scope"] == "media_preparation"
    assert client.get(f"/v1/jobs/{first.json()['id']}", headers=auth).json()["artifacts"] == []
    other = upload(client, auth, project_id, mp4_header).json()
    conflict = client.post(route, json={"video_id": other["id"]}, headers=headers)
    assert conflict.status_code == 409


def test_owner_filter_prevents_cross_project_access(client, application, auth):
    owner, project = uuid4(), uuid4()
    with application.state.session_factory.begin() as session:
        session.add(User(id=owner, local_code=f"fixture:{owner}"))
        session.flush()
        session.add(Project(id=project, user_id=owner, title="Outro projeto fictício"))
    assert client.get(f"/v1/projects/{project}", headers=auth).status_code == 404


def test_cookie_authentication_requires_origin_for_writes(client, settings):
    login = client.post(
        "/v1/auth/session", json={"token": settings.local_api_token.get_secret_value()}
    )
    assert login.status_code == 200
    assert "httponly" in login.headers["set-cookie"].lower()
    assert "samesite=strict" in login.headers["set-cookie"].lower()
    assert client.get("/v1/projects").status_code == 200
    assert client.post("/v1/projects", json={"title": "Fictício"}).status_code == 403
    assert (
        client.post(
            "/v1/projects", json={"title": "Fictício"}, headers={"Origin": "http://testserver"}
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/v1/projects",
            json={"title": "Fictício"},
            headers={"Origin": "https://untrusted.invalid"},
        ).status_code
        == 403
    )


def test_invalid_credentials_are_not_echoed(client):
    secret = "invalid-fixture-token-no-production-use"
    response = client.post("/v1/auth/session", json={"token": secret})
    assert response.status_code == 401
    assert secret not in response.text
    short = client.post("/v1/auth/session", json={"token": "short-fixture"})
    assert short.status_code == 422 and "short-fixture" not in short.text


def test_invalid_host_and_origin(client, auth):
    assert client.get("/health/live", headers={"Host": "untrusted.invalid"}).status_code == 400
    assert (
        client.get(
            "/v1/projects", headers=auth | {"Origin": "https://untrusted.invalid"}
        ).status_code
        == 403
    )


def test_source_urls_are_not_enabled(client, auth, project_id):
    response = client.post(
        f"/v1/projects/{project_id}/imports", headers=auth, json={"url": "http://127.0.0.1/private"}
    )
    assert response.status_code == 404
