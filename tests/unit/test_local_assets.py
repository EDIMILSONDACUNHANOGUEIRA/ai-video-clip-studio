from uuid import UUID

import pytest
from sqlalchemy import select
from test_ai_edit_api import ready

from backend.models import MediaArtifact, ProcessingJob
from workers.ai_editor.asset_agents import BrollAgent, ImageAgent
from workers.assets.providers import LocalMediaAssetProvider
from workers.tasks.assets import process_asset_job


def test_local_upload_is_idempotent_and_normalized_without_external_calls(
    client, auth, project_id, mp4_header, application, settings, monkeypatch
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    headers = auth | {"Idempotency-Key": "owned-image"}
    data = {"kind": "image", "topic": "technology", "authorized": "true"}
    content = b"\x89PNG\r\n\x1a\nfictional-unit-test"
    url = f"/v1/clips/{clip_id}/local-assets"
    first = client.post(
        url, headers=headers, data=data, files={"file": ("private-title.png", content, "image/png")}
    )
    assert first.status_code == 202
    assert (
        client.post(
            url, headers=headers, data=data, files={"file": ("another.png", content, "image/png")}
        ).json()
        == first.json()
    )
    assert (
        client.post(
            url,
            headers=headers,
            data=data,
            files={"file": ("different.png", content + b"changed", "image/png")},
        ).status_code
        == 409
    )

    def normalize(raw, selected, workspace, settings, **kwargs):
        assert raw == content and selected["provider"] == "local"
        assert "private-title" not in str(selected)
        path = workspace / "normalized.mp4"
        path.write_bytes(b"fictional-normalized")
        return path, dict(selected, normalization="asset-normalization-v1", duration_us=4_000_000)

    monkeypatch.setattr(
        "workers.tasks.assets.provider_for",
        lambda *a: (_ for _ in ()).throw(AssertionError("No external provider")),
    )
    process_asset_job(
        first.json()["id"],
        settings,
        session_factory=application.state.session_factory,
        normalizer=normalize,
    )
    with application.state.session_factory() as session:
        job = session.get(ProcessingJob, UUID(first.json()["id"]))
        assert job.status == "COMPLETED"
        row = session.scalar(
            select(MediaArtifact).where(
                MediaArtifact.job_id == job.id, MediaArtifact.kind == "EXTERNAL_ASSET"
            )
        )
        ImageAgent().validate(row.metadata_json)
        assert row.metadata_json["license"] == "owned"


@pytest.mark.parametrize(
    "authorized,kind,body",
    [
        ("false", "image", b"\x89PNG\r\n\x1a\nfake"),
        ("true", "image", b"<script>fictional</script>"),
        ("true", "sound", b"not-audio"),
    ],
)
def test_local_assets_require_authorization_and_matching_signature(
    client, auth, project_id, mp4_header, application, authorized, kind, body
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    response = client.post(
        f"/v1/clips/{clip_id}/local-assets",
        headers=auth | {"Idempotency-Key": "invalid"},
        data={
            "kind": kind,
            "topic": "click" if kind == "sound" else "technology",
            "authorized": authorized,
        },
        files={"file": ("fake", body, "application/octet-stream")},
    )
    assert response.status_code == 422


def test_local_catalog_rejects_unlicensed_or_unrelated_asset():
    good = {
        "provider": "local",
        "license": "owned",
        "kind": "video",
        "topic": "technology",
        "authorization_declared": True,
        "normalization": "asset-normalization-v1",
    }
    catalog = LocalMediaAssetProvider(
        [good, good | {"license": "unknown"}, good | {"topic": "nature"}]
    )
    assert catalog.search("technology", "video") == [good]
    BrollAgent().validate(good)
    with pytest.raises(ValueError):
        BrollAgent().validate(good | {"license": "unknown"})
