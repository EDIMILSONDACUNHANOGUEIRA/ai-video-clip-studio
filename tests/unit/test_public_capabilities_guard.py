"""Only narrowly defined signed capability handlers may bypass session authentication.

These tests exercise the middleware boundary; billing and marketing route tests separately
verify the signatures before any provider event or personal information is accepted.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from backend.api.security import RequestGuard


@pytest.fixture
def guard_client():
    settings = SimpleNamespace(
        is_cloud=True,
        allowed_origins=["https://app.example.test"],
        max_upload_bytes=4096,
        asset_max_bytes=4096,
    )
    async def signed_handler_boundary(request):
        return JSONResponse({"handler_reached": True})

    app = Starlette(
        routes=[Route("/{path:path}", signed_handler_boundary,
                      methods=["GET", "HEAD", "POST", "PUT", "DELETE"])]
    )
    app.add_middleware(RequestGuard, settings=settings)
    return TestClient(app)


def test_exact_provider_webhook_does_not_need_browser_origin_or_session(guard_client):
    assert guard_client.post("/v1/billing/webhook", content=b"{}").status_code == 200
    for path in ("/v1/billing/webhook/", "/v1/billing/webhook/extra", "/v1/billing/other"):
        assert guard_client.post(path, content=b"{}").status_code == 401
    assert guard_client.get("/v1/billing/webhook").status_code == 401


def test_provider_webhook_body_is_still_bounded(guard_client):
    response = guard_client.post("/v1/billing/webhook", content=b"x" * 65537)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "UPLOAD_TOO_LARGE"


def test_unsubscribe_capability_requires_browser_origin(guard_client):
    response = guard_client.post("/v1/marketing/unsubscribe", json={})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CSRF_ORIGIN_REQUIRED"
    assert guard_client.post(
        "/v1/marketing/unsubscribe", json={}, headers={"Origin": "https://app.example.test"}
    ).status_code == 200
    assert guard_client.post(
        "/v1/marketing/unsubscribe", json={}, headers={"Origin": "https://other.example.test"}
    ).status_code == 403


@pytest.mark.parametrize("action", ["open", "click"])
def test_only_exact_post_marketing_offer_capabilities_are_public_and_require_origin(guard_client, action):
    path = f"/v1/marketing/offers/{uuid4()}/{action}"
    headers = {"Origin": "https://app.example.test"}
    assert guard_client.post(path, headers=headers).status_code == 200
    assert guard_client.post(path).status_code == 403
    assert guard_client.get(path).status_code == 401
    assert guard_client.post(path + "/extra", headers=headers).status_code == 401
    assert guard_client.post(path.replace("/offers/", "/offers/invalid-"), headers=headers).status_code == 401


@pytest.mark.parametrize(
    "path",
    ["/v1/marketing/offers", "/v1/marketing/preferences", "/v1/billing/checkout"],
)
def test_neighboring_business_routes_keep_session_authentication(guard_client, path):
    assert guard_client.get(path).status_code == 401
