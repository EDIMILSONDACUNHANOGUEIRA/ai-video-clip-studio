import asyncio
import json
import random
import struct
import zlib

import pytest


def _raw_request(application, *, path, headers=(), body_chunks=(), forbidden_receive=False):
    """Exercise the actual ASGI middleware stack without HTTP client body buffering."""
    received = 0
    sent = []
    chunks = list(body_chunks)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": list(headers),
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
    }

    async def receive():
        nonlocal received
        if forbidden_receive:
            raise AssertionError("Rejected request consumed body before authorization")
        received += 1
        if received <= len(chunks):
            return {
                "type": "http.request",
                "body": chunks[received - 1],
                "more_body": received < len(chunks),
            }
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(application(scope, receive, send))
    status = next(message["status"] for message in sent if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )
    return status, response_body, received


def _token_headers(settings):
    # Fixtures contain only synthetic, never deployed credentials.
    return [
        (b"host", b"testserver"),
        (b"authorization", f"Bearer {settings.local_api_token.get_secret_value()}".encode()),
    ]


def test_chunked_upload_without_content_length_is_rejected_at_stream_limit(
    application,
    settings,
    project_id,
):
    boundary = b"synthetic-upload-boundary"
    prefix = (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="authorized"\r\n\r\ntrue\r\n'
        b"--"
        + boundary
        + b'\r\nContent-Disposition: form-data; name="file"; filename="fixture.mp4"\r\n'
        b"Content-Type: video/mp4\r\n\r\n"
    )
    payload = prefix + b"x" * (settings.max_upload_bytes + 65536 + 1)
    payload += b"\r\n--" + boundary + b"--\r\n"
    chunks = [payload[offset : offset + 8192] for offset in range(0, len(payload), 8192)]
    headers = _token_headers(settings) + [
        (b"content-type", b"multipart/form-data; boundary=" + boundary),
        (b"transfer-encoding", b"chunked"),
    ]
    status, response, received = _raw_request(
        application,
        path=f"/v1/projects/{project_id}/videos",
        headers=headers,
        body_chunks=chunks,
    )
    assert status == 413
    assert json.loads(response)["error"]["code"] == "UPLOAD_TOO_LARGE"
    assert received > 1


def test_unauthenticated_request_is_rejected_without_receiving_a_body(application):
    status, response, received = _raw_request(
        application,
        path="/v1/projects",
        headers=[(b"host", b"testserver")],
        forbidden_receive=True,
    )
    assert status == 401
    assert json.loads(response)["error"]["code"] == "AUTH_REQUIRED"
    assert received == 0


@pytest.mark.parametrize(
    ("guard_header", "expected_status"),
    [((b"host", b"untrusted.invalid"), 400), ((b"origin", b"https://untrusted.invalid"), 403)],
)
def test_host_and_origin_are_checked_before_receiving_body(
    application,
    settings,
    guard_header,
    expected_status,
):
    headers = [header for header in _token_headers(settings) if header[0] != guard_header[0]]
    headers.append(guard_header)
    status, _, received = _raw_request(
        application,
        path="/v1/projects",
        headers=headers,
        forbidden_receive=True,
    )
    assert status == expected_status
    assert received == 0


@pytest.mark.parametrize(
    ("origin", "expected_status"),
    [(None, 403), ("https://untrusted.invalid", 403), ("http://testserver", 201)],
)
def test_signed_cookie_write_requires_an_allowed_origin(
    application,
    client,
    settings,
    origin,
    expected_status,
):
    login = client.post(
        "/v1/auth/session", json={"token": settings.local_api_token.get_secret_value()}
    )
    assert login.status_code == 200
    cookie = client.cookies.get("studio_session")
    headers = [
        (b"host", b"testserver"),
        (b"content-type", b"application/json"),
        (b"cookie", f"studio_session={cookie}".encode()),
    ]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    status, _, received = _raw_request(
        application,
        path="/v1/projects",
        headers=headers,
        body_chunks=[b'{"title":"Projeto sintetico"}'],
        forbidden_receive=expected_status != 201,
    )
    assert status == expected_status
    assert received > 0 if expected_status == 201 else received == 0


def test_tampered_session_cookie_never_authorizes_body_consumption(application, client, settings):
    login = client.post(
        "/v1/auth/session", json={"token": settings.local_api_token.get_secret_value()}
    )
    assert login.status_code == 200
    cookie = client.cookies.get("studio_session") + "tampered"
    status, response, received = _raw_request(
        application,
        path="/v1/projects",
        headers=[
            (b"host", b"testserver"),
            (b"origin", b"http://testserver"),
            (b"cookie", f"studio_session={cookie}".encode()),
        ],
        forbidden_receive=True,
    )
    assert status == 401
    assert json.loads(response)["error"]["code"] == "AUTH_REQUIRED"
    assert received == 0


def _local_asset_body(content):
    boundary = b"synthetic-local-asset-boundary"
    fields = b"".join(
        b"--"
        + boundary
        + b'\r\nContent-Disposition: form-data; name="'
        + name
        + b'"\r\n\r\n'
        + value
        + b"\r\n"
        for name, value in [
            (b"kind", b"image"),
            (b"topic", b"technology"),
            (b"authorized", b"true"),
        ]
    )
    payload = (
        fields
        + b"--"
        + boundary
        + b'\r\nContent-Disposition: form-data; name="file"; filename="fixture.png"\r\n'
        + b"Content-Type: image/png\r\n\r\n"
        + content
        + b"\r\n--"
        + boundary
        + b"--\r\n"
    )
    return boundary, payload


def test_chunked_local_asset_over_64k_is_accepted_under_its_own_limit(
    application, settings, client, auth, project_id, mp4_header
):
    from test_ai_edit_api import ready

    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    settings.asset_max_bytes = 128 * 1024

    def png_chunk(kind, data):
        chunk = kind + data
        return struct.pack(">I", len(data)) + chunk + struct.pack(">I", zlib.crc32(chunk))

    pixels = random.Random(0).randbytes(200 * 150 * 3)
    scanlines = b"".join(
        b"\x00" + pixels[start : start + 600] for start in range(0, len(pixels), 600)
    )
    content = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 200, 150, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(scanlines))
        + png_chunk(b"IEND", b"")
    )
    boundary, payload = _local_asset_body(content)
    assert 65536 < len(payload) < settings.asset_max_bytes
    chunks = [payload[offset : offset + 8192] for offset in range(0, len(payload), 8192)]
    status, response, received = _raw_request(
        application,
        path=f"/v1/clips/{clip_id}/local-assets",
        headers=_token_headers(settings)
        + [
            (b"content-type", b"multipart/form-data; boundary=" + boundary),
            (b"idempotency-key", b"synthetic-chunked-local-asset"),
            (b"transfer-encoding", b"chunked"),
        ],
        body_chunks=chunks,
    )
    assert status == 202
    assert json.loads(response)["scope"] == "asset_local"
    assert received == len(chunks)


def test_local_asset_declared_over_stream_limit_is_rejected_before_receiving(application, settings):
    settings.asset_max_bytes = 128 * 1024
    status, response, received = _raw_request(
        application,
        path="/v1/clips/11111111-1111-4111-8111-111111111111/local-assets",
        headers=_token_headers(settings)
        + [(b"content-length", str(settings.asset_max_bytes + 65536 + 1).encode())],
        forbidden_receive=True,
    )
    assert status == 413
    assert json.loads(response)["error"]["code"] == "UPLOAD_TOO_LARGE"
    assert received == 0


def test_chunked_local_asset_over_stream_limit_is_rejected(
    application, settings, client, auth, project_id, mp4_header
):
    from test_ai_edit_api import ready

    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    settings.asset_max_bytes = 128 * 1024
    boundary, payload = _local_asset_body(
        b"\x89PNG\r\n\x1a\n" + b"x" * (settings.asset_max_bytes + 65536 + 1)
    )
    chunks = [payload[offset : offset + 8192] for offset in range(0, len(payload), 8192)]
    status, response, received = _raw_request(
        application,
        path=f"/v1/clips/{clip_id}/local-assets",
        headers=_token_headers(settings)
        + [
            (b"content-type", b"multipart/form-data; boundary=" + boundary),
            (b"idempotency-key", b"synthetic-over-stream-limit"),
            (b"transfer-encoding", b"chunked"),
        ],
        body_chunks=chunks,
    )
    assert status == 413
    assert json.loads(response)["error"]["code"] == "UPLOAD_TOO_LARGE"
    assert 1 < received <= len(chunks)


def test_local_asset_file_limit_is_not_increased_by_multipart_margin(
    application, settings, client, auth, project_id, mp4_header
):
    from test_ai_edit_api import ready

    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    settings.asset_max_bytes = 128 * 1024
    content = b"\x89PNG\r\n\x1a\n" + b"x" * (settings.asset_max_bytes - 7)
    assert len(content) == settings.asset_max_bytes + 1
    response = client.post(
        f"/v1/clips/{clip_id}/local-assets",
        headers=auth | {"Idempotency-Key": "synthetic-over-file-limit"},
        data={"kind": "image", "topic": "technology", "authorized": "true"},
        files={"file": ("fixture.png", content, "image/png")},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "ASSET_MEDIA_INVALID"


def test_unauthenticated_local_asset_upload_never_receives_body(application):
    status, response, received = _raw_request(
        application,
        path="/v1/clips/11111111-1111-4111-8111-111111111111/local-assets",
        headers=[(b"host", b"testserver")],
        forbidden_receive=True,
    )
    assert status == 401
    assert json.loads(response)["error"]["code"] == "AUTH_REQUIRED"
    assert received == 0
