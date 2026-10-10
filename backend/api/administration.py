"""Dedicated administrative routes; regular project routes remain strictly owner-scoped."""

from uuid import UUID

from fastapi import Depends, Query
from sqlalchemy import select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import (
    AdminAuditEvent,
    Clip,
    ClipRevision,
    MediaArtifact,
    Plan,
    ProcessingJob,
    Project,
    User,
)
from backend.schemas.administration import (
    AdminCreateUser,
    AdminUpdateUser,
    CampaignCommand,
    PlanDefinition,
    PlanGrant,
    Reason,
)
from backend.services import administration as service
from backend.services import marketing, retention


def register_administration_routes(app, settings, sessions, storage):
    @app.get("/v1/admin/config")
    def configuration(owner: UUID = Depends(current_user)):
        with sessions() as session:
            user = session.get(User, owner)
            return {"enabled": bool(settings.is_cloud and settings.administration_enabled and user
                                     and user.role == "admin" and not user.disabled and user.email_verified_at),
                    "marketing_enabled": marketing.enabled(settings)}

    @app.get("/v1/admin/dashboard")
    def dashboard(owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            result = service.dashboard(session, settings)
            service.audit(session, owner, "dashboard.read", "Consulta do painel administrativo")
            return result

    @app.get("/v1/admin/plans")
    def plans(owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            result = [{"id": row.id, "title": row.title, "storage_bytes": row.storage_bytes,
                       "cpu_render_seconds": row.cpu_render_seconds, "gpu_seconds": row.gpu_seconds,
                       "generative_jobs": row.generative_jobs, "period_days": row.period_days}
                      for row in session.scalars(select(Plan).order_by(Plan.id))]
            service.audit(session, owner, "plans.read", "Consulta dos planos disponíveis")
            return result

    @app.get("/v1/admin/users")
    def users(offset: int = Query(default=0, ge=0, le=1000000), limit: int = Query(default=50, ge=1, le=100),
              owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            rows = list(session.scalars(select(User).where(User.email.is_not(None)).order_by(User.created_at.desc(), User.id)
                                        .offset(offset).limit(limit)))
            service.audit(session, owner, "users.read", "Consulta paginada das contas", details={"offset": offset, "limit": limit})
            return [service.user_view(session, row) for row in rows]

    @app.put("/v1/admin/plans/{identifier}")
    def configure_plan(identifier: str, body: PlanDefinition, owner: UUID = Depends(current_user)):
        import re
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", identifier) or identifier == "local":
            raise DomainError("PLAN_INVALID", "Identificador de plano inválido.", 422)
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            row = session.get(Plan, identifier, with_for_update=True)
            if row is None:
                row = Plan(id=identifier)
                session.add(row)
            values = body.model_dump(exclude={"reason"})
            for key, value in values.items():
                setattr(row, key, value)
            service.audit(session, owner, "plan.configure", body.reason, details={"plan": identifier, **values})
            return {"id": identifier, **values}

    @app.post("/v1/admin/users", status_code=201)
    def create_user(body: AdminCreateUser, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            actor = service.require_admin(session, settings, owner)
            return service.create_user(session, actor, body)

    @app.patch("/v1/admin/users/{identifier}")
    def update_user(identifier: UUID, body: AdminUpdateUser, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            actor = service.require_admin(session, settings, owner)
            return service.update_user(session, actor, identifier, body)

    @app.post("/v1/admin/users/{identifier}/grant")
    def grant(identifier: UUID, body: PlanGrant, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            actor = service.require_admin(session, settings, owner)
            return service.grant_plan(session, actor, identifier, body)

    @app.post("/v1/admin/users/{identifier}/projects")
    def projects(identifier: UUID, body: Reason, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            if session.get(User, identifier) is None:
                raise DomainError("NOT_FOUND", "Conta não encontrada.", 404)
            result = [{"id": p.id, "title": p.title, "created_at": p.created_at} for p in session.scalars(
                select(Project).where(Project.user_id == identifier).order_by(Project.created_at.desc()).limit(100))]
            service.audit(session, owner, "user.projects.read", body.reason, target_id=identifier)
            return result

    @app.post("/v1/admin/projects/{identifier}/clips")
    def clips(identifier: UUID, body: Reason, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            project = session.get(Project, identifier)
            if project is None:
                raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
            result = []
            artifacts = list(session.scalars(select(MediaArtifact).where(
                MediaArtifact.project_id == project.id).order_by(MediaArtifact.created_at.desc()).limit(500)))
            for clip in session.scalars(select(Clip).where(Clip.project_id == identifier).order_by(Clip.created_at.desc()).limit(100)):
                revision = session.scalar(select(ClipRevision).where(ClipRevision.clip_id == clip.id,
                                                                    ClipRevision.revision == clip.current_revision))
                # Revision/job metadata links derived files to the clip; never expose another clip's output.
                linked = [item for item in artifacts if str(item.metadata_json.get("clip_id", "")) == str(clip.id)]
                result.append({"id": clip.id, "revision": clip.current_revision,
                               "document": revision.document if revision else None,
                               "artifacts": [{"id": item.id, "mime_type": item.mime_type, "kind": item.kind,
                                              "revision": item.metadata_json.get("revision")}
                                             for item in linked[:50]]})
            service.audit(session, owner, "project.clips.read", body.reason, target_id=project.user_id, project_id=identifier)
            return result

    @app.post("/v1/admin/artifacts/{identifier}/download-url")
    def artifact(identifier: UUID, body: Reason, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            row = session.execute(select(MediaArtifact, Project).join(ProcessingJob,
                    MediaArtifact.job_id == ProcessingJob.id).join(Project, ProcessingJob.project_id == Project.id)
                    .where(MediaArtifact.id == identifier)).first()
            if row is None:
                raise DomainError("NOT_FOUND", "Arquivo não encontrado.", 404)
            obj, project = row
            retention.require_available(session, settings, obj.storage_key)
            # URL generation stays in the audited transaction. It is short-lived and owner-bound.
            signed = storage.presign_download(obj.storage_key, filename=f"clip-{obj.id}.mp4",
                        content_type=obj.mime_type, ttl=min(300, settings.storage_url_ttl_seconds), owner=str(owner))
            service.audit(session, owner, "artifact.download", body.reason, target_id=project.user_id,
                          project_id=project.id, details={"artifact_id": str(obj.id)})
            return {"url": signed.url, "expires_at": signed.expires_at}

    @app.get("/v1/admin/audit")
    def audit(offset: int = Query(default=0, ge=0, le=1000000), limit: int = Query(default=50, ge=1, le=100),
              owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            rows = session.scalars(select(AdminAuditEvent).order_by(AdminAuditEvent.occurred_at.desc(), AdminAuditEvent.id)
                                    .offset(offset).limit(limit))
            result = [{name: getattr(row, name) for name in ("id", "actor_id", "target_id", "project_id", "action", "reason", "details", "occurred_at")}
                      for row in rows]
            service.audit(session, owner, "audit.read", "Consulta da trilha de auditoria")
            return result

    @app.get("/v1/admin/campaigns")
    def campaigns(owner: UUID = Depends(current_user)):
        from backend.models import MarketingCampaign
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            result = [marketing.campaign_view(row) for row in session.scalars(select(MarketingCampaign).limit(100))]
            service.audit(session, owner, "campaigns.read", "Consulta das campanhas configuradas")
            return result

    @app.post("/v1/admin/campaigns", status_code=201)
    def create_campaign(body: CampaignCommand, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            row = marketing.save_campaign(session, body)
            service.audit(session, owner, "campaign.create", body.reason, details={"campaign_id": str(row.id), "enabled": row.enabled})
            return marketing.campaign_view(row)

    @app.put("/v1/admin/campaigns/{identifier}")
    def update_campaign(identifier: UUID, body: CampaignCommand, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            service.require_admin(session, settings, owner)
            row = marketing.save_campaign(session, body, identifier=identifier)
            service.audit(session, owner, "campaign.update", body.reason, details={"campaign_id": str(row.id), "enabled": row.enabled})
            return marketing.campaign_view(row)
