"""Synthetic audited downloads with actual signed local capabilities and owner sessions."""

import io
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_cloud_mode import ORIGIN, account, cloud_settings, seed_plans, signed_in

from backend.models import (
    AdminAuditEvent,
    Base,
    MediaArtifact,
    ProcessingJob,
    Project,
    Video,
    utcnow,
)
from backend.models.commercial import RetainedObject
from storage.local import LocalStorageProvider
from storage.signing import UrlSigner


@pytest.fixture
def audited_download(tmp_path, monkeypatch):
    import backend.api.main as main
    settings = cloud_settings(tmp_path, administration_enabled=True)
    storage = LocalStorageProvider(settings.storage_root,
                                   UrlSigner(settings.session_secret.get_secret_value()))
    monkeypatch.setattr(main, "create_storage", lambda _: storage)
    app = main.create_app(settings, publisher=lambda _: None)
    Base.metadata.create_all(app.state.engine)
    seed_plans(app.state.session_factory)
    from test_cloud_mode import FakeRedis
    app.state.redis_factory = lambda: FakeRedis()
    admin, owner = account(app, "admin@example.invalid", role="admin"), account(app, "owner@example.invalid")
    project, video, job, artifact = uuid4(), uuid4(), uuid4(), uuid4()
    content = b"synthetic-audited-artifact"
    obj = storage.put(f"users/{owner}/projects/{project}/artifacts/{artifact}.mp4", io.BytesIO(content), 100)
    with app.state.session_factory.begin() as session:
        session.add(Project(id=project, user_id=owner, title="Projeto fictício"))
        session.flush()
        session.add(Video(id=video, project_id=project, status="READY", storage_key=f"sources/{video}.mp4",
            checksum="0" * 64, bytes=100, mime_type="video/mp4", original_name="synthetic.mp4"))
        session.flush()
        session.add(ProcessingJob(id=job, project_id=project, video_id=video, owner_id=owner,
            idempotency_key="fixture", payload_hash="0" * 64, status="COMPLETED"))
        session.flush()
        session.add(MediaArtifact(id=artifact, job_id=job, project_id=project, kind="CLIP_1",
            storage_key=obj.key, checksum=obj.checksum, bytes=obj.size, mime_type="video/mp4"))
    return app, settings, admin, owner, project, artifact, obj, content


def test_admin_download_requires_dedicated_audit_route_and_owner_bound_capability(audited_download):
    app, _, admin, owner, project, artifact, _, content = audited_download
    reason = {"reason": "Suporte autorizado na conta fictícia"}
    with signed_in(app, "admin@example.invalid") as administrator:
        assert administrator.get(f"/v1/artifacts/{artifact}/download-url").status_code == 404
        response = administrator.post(f"/v1/admin/artifacts/{artifact}/download-url", json=reason, headers=ORIGIN)
        assert response.status_code == 200, response.text
        path = response.json()["url"]
        assert path.startswith("/v1/storage/downloads/")
        assert administrator.get(path).content == content
    with signed_in(app, "owner@example.invalid") as person:
        assert person.post(f"/v1/admin/artifacts/{artifact}/download-url", json=reason, headers=ORIGIN).status_code == 403
        assert person.get(path).status_code == 403
    with app.state.session_factory() as session:
        rows = session.scalars(select(AdminAuditEvent).where(AdminAuditEvent.action == "artifact.download")).all()
        assert len(rows) == 1 and rows[0].actor_id == admin and rows[0].target_id == owner
        assert rows[0].project_id == project and rows[0].details == {"artifact_id": str(artifact)}


def test_retention_expiry_blocks_new_and_already_signed_downloads(audited_download):
    app, settings, _, owner, project, artifact, obj, _ = audited_download
    settings.commercial_enabled = settings.retention_enabled = True
    with signed_in(app, "owner@example.invalid") as person:
        signed = person.get(f"/v1/artifacts/{artifact}/download-url")
        assert signed.status_code == 200
        path = signed.json()["url"]
        with app.state.session_factory.begin() as session:
            session.add(RetainedObject(owner_id=owner, project_id=project, resource_id=artifact, kind="edit",
                storage_key=obj.key, checksum=obj.checksum, bytes=obj.size, mime_type="video/mp4",
                expires_at=utcnow() - timedelta(seconds=1)))
        assert person.get(f"/v1/artifacts/{artifact}/download-url").status_code == 410
        assert person.get(path).status_code == 410
    with signed_in(app, "admin@example.invalid") as administrator:
        response = administrator.post(f"/v1/admin/artifacts/{artifact}/download-url",
            json={"reason": "Teste do prazo de arquivo fictício"}, headers=ORIGIN)
        assert response.status_code == 410
