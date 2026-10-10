import asyncio
import contextlib
import time
from contextlib import asynccontextmanager
from uuid import UUID, uuid4, uuid5

from fastapi import Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse, RedirectResponse

from backend.api.advanced import register_advanced_routes
from backend.api.advanced_timeline import register_advanced_timeline_routes
from backend.api.assets import register_asset_routes
from backend.api.auto_edit import register_auto_edit_routes
from backend.api.deletion import register_deletion_routes
from backend.api.editorial import register_editorial_routes
from backend.api.runtime import register_runtime_routes
from backend.api.security import (
    BodyLimitExceeded,
    RequestGuard,
    SecurityHeaders,
    authenticate_session,
    csrf_token,
    current_user,
)
from backend.api.storage import register_storage_routes
from backend.core.database import make_engine, make_session_factory
from backend.core.deployment import require_valid_deployment
from backend.core.errors import DomainError
from backend.core.observability import configure_logging
from backend.core.settings import Settings
from backend.models import JobEvent, JobStep, MediaArtifact, ProcessingJob, Project, User, Video
from backend.schemas.api import ProcessingCreate, ProjectCreate, SessionCreate
from backend.services import marketing, quotas, rate_limit, retention
from backend.services.account_lifecycle import AccountPurger
from backend.services.auto_edit import AutoEditCoordinator, auto_edit_view
from backend.services.dispatcher import OutboxDispatcher
from backend.services.imports import canonical_video_url
from backend.services.jobs import JobService
from backend.services.mail import MailQueue
from backend.services.music_validation import QueuedMusicValidation
from backend.services.realtime import register_realtime_routes
from backend.services.uploads import validate_upload_label
from storage import create_storage
from storage.keys import object_key
from workers.queue import make_publisher


class VideoImport(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    authorized: bool = False


def project_view(project: Project):
    return {
        "id": project.id,
        "title": project.title,
        "platform": project.platform,
        "duration_preset": project.duration_preset,
        "style": project.style,
        "created_at": project.created_at,
    }


def video_view(video: Video):
    return {
        "id": video.id,
        "project_id": video.project_id,
        "status": video.status,
        "bytes": video.bytes,
        "mime_type": video.mime_type,
        "duration_us": video.duration_us,
        "error_code": video.error_code,
        "validation": "pending" if video.status == "QUARANTINED" else video.status.lower(),
        "upload_complete": bool(video.media_metadata.get("upload_complete")),
    }


def job_view(job):
    return {
        "id": job.id,
        "project_id": job.project_id,
        "video_id": job.video_id,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "attempts": job.attempts,
        "error": {"code": job.error_code, "message": job.error_message} if job.error_code else None,
        "cancel_requested": bool((job.configuration or {}).get("cancel_requested")),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "scope": job.configuration.get("pipeline", "media_preparation"),
        **({"auto_edit": auto_edit_view(job)} if job.auto_edit_status else {}),
    }


def create_app(
    settings: Settings | None = None, *, publisher=None, music_validation=None
) -> FastAPI:
    settings = settings or Settings()
    require_valid_deployment(settings)  # cloud mode refuses an unsafe configuration up front
    configure_logging(settings, "api")
    engine = make_engine(settings.database_url.get_secret_value())
    sessions = make_session_factory(engine, settings=settings)
    storage = create_storage(settings)
    jobs = JobService(sessions, settings)
    auto_edits = AutoEditCoordinator(sessions, jobs, settings)
    dispatcher = OutboxDispatcher(
        sessions, settings, publisher or make_publisher(settings, sessions)
    )
    # Accounts whose deletion was requested are purged in the background (cloud mode only).
    purger = AccountPurger(sessions, storage, jobs, settings) if settings.is_cloud else None
    maintenance_last = 0.0

    def commercial_maintenance():
        nonlocal maintenance_last
        now = time.monotonic()
        if now - maintenance_last < settings.commercial_maintenance_seconds:
            return
        maintenance_last = now
        if retention.enabled(settings):
            retention.run_daily(sessions, settings, storage, notify=MailQueue(settings),
                                dry_run=not settings.retention_delete_enabled)
        if marketing.enabled(settings):
            marketing.run_campaigns(sessions, settings)

    async def dispatch_loop():
        while True:
            try:
                await asyncio.to_thread(jobs.reconcile_expired)
                await asyncio.to_thread(auto_edits.tick)
                await asyncio.to_thread(dispatcher.tick)
                if purger is not None:
                    await asyncio.to_thread(purger.tick)
            except Exception:
                # The durable outbox remains pending. No exception text may expose a DSN.
                pass
            await asyncio.sleep(settings.dispatcher_interval_seconds)

    async def commercial_loop():
        # Provider/SMTP/expiration work must never hold up the durable job dispatcher.
        while True:
            try:
                await asyncio.to_thread(commercial_maintenance)
            except Exception:
                pass  # retry on a later bounded maintenance interval, without logging provider data
            await asyncio.sleep(min(60, settings.commercial_maintenance_seconds))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            with sessions.begin() as session:
                # Cloud mode has accounts only; the passwordless local operator is not created.
                if not settings.is_cloud and session.get(User, settings.local_user_id) is None:
                    session.add(
                        User(
                            id=settings.local_user_id,
                            local_code=f"operator:{settings.local_user_id}",
                        )
                    )
        except SQLAlchemyError:
            engine.dispose()
            raise RuntimeError("Database not ready; run the documented migrations") from None
        task = asyncio.create_task(dispatch_loop()) if settings.dispatcher_enabled else None
        commercial_task = asyncio.create_task(commercial_loop()) if settings.dispatcher_enabled and settings.commercial_enabled else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if commercial_task:
                commercial_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await commercial_task
            engine.dispose()

    app = FastAPI(
        title="AI Video Clip Studio",
        version="0.3.0",
        lifespan=lifespan,
        description="API local de transcrição, seleção de trechos e edição com revisões preservadas.",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = sessions
    app.state.storage = storage
    app.state.jobs = jobs
    app.state.dispatcher = dispatcher
    app.state.account_purger = purger
    app.state.music_validation = music_validation or QueuedMusicValidation(settings)
    app.state.auto_edits = auto_edits
    register_auto_edit_routes(app, auto_edits)
    register_realtime_routes(app, sessions)
    # Order matters: security headers -> trusted host -> signed session -> auth/body guard -> routing.
    app.add_middleware(RequestGuard, settings=settings)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret.get_secret_value(),
        session_cookie="studio_session",
        max_age=settings.session_max_age,
        same_site="strict",
        https_only=settings.cookie_secure,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(SecurityHeaders, settings=settings)

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, exc.status_code)

    @app.exception_handler(BodyLimitExceeded)
    async def oversized_stream(request: Request, exc: BodyLimitExceeded):
        return JSONResponse({"error": {"code": "UPLOAD_TOO_LARGE"}}, 413)

    @app.exception_handler(RequestValidationError)
    async def request_error(request: Request, exc: RequestValidationError):
        # Avoid FastAPI's default echo of input values, including login tokens.
        fields = [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse({"error": {"code": "VALIDATION_ERROR", "fields": fields}}, 422)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        return JSONResponse({"error": {"code": "DATABASE_UNAVAILABLE"}}, 503)

    @app.exception_handler(OSError)
    async def storage_error(request: Request, exc: OSError):
        return JSONResponse({"error": {"code": "STORAGE_UNAVAILABLE"}}, 503)

    def owned_project(session, project_id, owner_id, *, lock=False):
        query = select(Project).where(Project.id == project_id, Project.user_id == owner_id)
        if lock:
            query = query.with_for_update()
        project = session.scalar(query)
        if project is None:
            raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
        if lock and project.config.get("deletion_pending"):
            raise DomainError("DELETION_PENDING", "A exclusão do projeto está em andamento.", 409)
        return project

    @app.get("/health/live")
    def live():
        return {"status": "ok", "version": "0.3.0"}

    @app.get("/health/ready")
    def ready():
        try:
            with sessions() as session:
                session.execute(text("SELECT 1"))
                session.execute(select(User.id).limit(1))
            from redis import Redis

            with Redis.from_url(
                settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
            ) as broker:
                broker.ping()
        except Exception:
            return JSONResponse({"status": "not_ready"}, 503)
        return {"status": "ready"}

    @app.post("/v1/auth/session")
    def login(body: SessionCreate, request: Request):
        if settings.is_cloud:
            raise DomainError("TOKEN_LOGIN_DISABLED", "Entre com e-mail e senha.", 403)
        authenticate_session(body.token.get_secret_value(), settings)
        request.session.clear()
        request.session["user_id"] = str(settings.local_user_id)
        return {"authenticated": True, "expires_in": settings.session_max_age,
                "csrf_token": csrf_token(request.session)}

    @app.delete("/v1/auth/session", status_code=204)
    def logout(request: Request):
        request.session.clear()

    @app.post("/v1/projects", status_code=201)
    def new_project(body: ProjectCreate, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            project = Project(
                id=uuid4(),
                user_id=owner,
                title=body.title.strip(),
                platform=body.platform.value,
                duration_preset=body.duration_preset.value,
                style=body.style.value,
                config=body.model_dump(mode="json"),
            )
            if not project.title:
                raise DomainError("INVALID_TITLE", "Informe um título.", 422)
            session.add(project)
            session.flush()
            result = project_view(project)
        return result

    @app.get("/v1/projects")
    def list_projects(owner: UUID = Depends(current_user)):
        with sessions() as session:
            return [
                project_view(p)
                for p in session.scalars(
                    select(Project)
                    .where(Project.user_id == owner)
                    .order_by(Project.created_at.desc())
                    .limit(100)
                )
            ]

    @app.get("/v1/projects/{project_id}")
    def get_project(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            return project_view(owned_project(session, project_id, owner))

    @app.post("/v1/projects/{project_id}/videos", status_code=201)
    def upload(
        project_id: UUID,
        request: Request,
        file: UploadFile = File(...),
        authorized: bool = Form(...),
        owner: UUID = Depends(current_user),
    ):
        rate_limit.request_limits(request, ("upload_account", str(owner)))
        if not authorized:
            raise DomainError(
                "AUTHORIZATION_REQUIRED", "Confirme a autorização para processar o vídeo.", 422
            )
        header = file.file.read(4096)
        file.file.seek(0)
        extension = validate_upload_label(file.filename, file.content_type, header)
        video_id = uuid4()
        key = object_key(settings.key_layout, f"sources/{video_id.hex}{extension}", user_id=owner, project_id=project_id)
        # Reserve row before I/O, without a long DB transaction or a user filename in paths.
        with sessions.begin() as session:
            owned_project(session, project_id, owner, lock=True)
            count = session.scalar(
                select(func.count()).select_from(Video).where(Video.project_id == project_id)
            )
            if count >= 20:
                raise DomainError("VIDEO_QUOTA", "Limite de vídeos por projeto atingido.", 429)
            quotas.require(session, settings, owner, "storage_bytes", file.size or 0)
            video = Video(
                id=video_id,
                project_id=project_id,
                storage_key=key,
                checksum="0" * 64,
                bytes=0,
                mime_type=file.content_type,
                original_name=file.filename,
                status="QUARANTINED",
                media_metadata={"upload_complete": False},
            )
            session.add(video)
        try:
            obj = storage.put(key, file.file, settings.max_upload_bytes)
            with sessions.begin() as session:
                video = session.get(Video, video_id)
                video.checksum, video.bytes = obj.checksum, obj.size
                video.media_metadata = {"upload_complete": True, "authorization_declared": True}
                retention.register_new(session, settings, video, owner, new_publication=True)
                result = video_view(video)
        except Exception as exc:
            with sessions.begin() as session:
                video = session.get(Video, video_id)
                video.status = "FAILED"
                video.error_code = exc.code if isinstance(exc, DomainError) else "UPLOAD_FAILED"
            raise
        return result

    @app.get("/v1/projects/{project_id}/videos")
    def list_videos(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            owned_project(session, project_id, owner)
            return [
                video_view(v)
                for v in session.scalars(select(Video).where(Video.project_id == project_id))
            ]

    @app.post("/v1/projects/{project_id}/video-imports", status_code=202)
    def import_video(
        project_id: UUID,
        body: VideoImport,
        request: Request,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        rate_limit.request_limits(request, ("import_account", str(owner)),
                                  ("import_ip", rate_limit.client_ip(request, settings)))
        if not settings.video_imports_enabled:
            raise DomainError("VIDEO_IMPORTS_DISABLED", "A importação por link está desativada.", 409)
        if not body.authorized:
            raise DomainError(
                "AUTHORIZATION_REQUIRED",
                "Confirme a autorização para baixar e processar o vídeo.",
                422,
            )
        url = canonical_video_url(body.url)
        video_id = uuid5(owner, f"video-import:{idempotency_key}")
        job = jobs.create(
            project_id,
            video_id,
            owner,
            idempotency_key,
            configuration={"pipeline": "download", "source_url": url},
        )
        with sessions() as session:
            video = video_view(session.get(Video, job.video_id))
        return {**job_view(job), "task_id": str(job.id), "video": video}

    @app.post("/v1/projects/{project_id}/processing-jobs", status_code=202)
    def process(
        project_id: UUID,
        body: ProcessingCreate,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        with sessions() as session:
            owned_project(session, project_id, owner)
            video = session.scalar(
                select(Video).where(Video.id == body.video_id, Video.project_id == project_id)
            )
            if video is None:
                raise DomainError("NOT_FOUND", "Vídeo não encontrado.", 404)
            if not video.media_metadata.get("upload_complete"):
                raise DomainError("UPLOAD_INCOMPLETE", "Upload ainda não foi concluído.", 409)
            retention.require_available(session, settings, video.storage_key)
        configuration = (
            {}
            if body.pipeline == "media_preparation"
            else body.model_dump(mode="json", exclude={"video_id", "auto_edit_options"})
        )
        request_configuration = None
        if body.category_package is not None:
            request_configuration = body.model_dump(mode="json", exclude={"video_id"})
            request_configuration["category_package"] = {
                "category":body.category_package.category,
                "overrides":body.category_package.overrides.model_dump(exclude_none=True),
            }
            request_configuration["auto_edit_options"] = (
                {field:getattr(body.auto_edit_options,field) for field in body.auto_edit_options.model_fields_set}
                if body.auto_edit_options is not None else None
            )
            for field in ("caption_style", "output_format", "crop_mode"):
                request_configuration.pop(field,None)
                if field in body.model_fields_set:
                    request_configuration[field] = getattr(body,field)
        if body.auto_edit_options is not None:
            if not settings.ai_editor_enabled:
                raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
            configuration["auto_edit_options"] = body.auto_edit_options.model_dump(mode="json")
        if body.category_package is not None:
            from workers.ai_editor.category_packages import resolve_package

            if not settings.ai_editor_enabled:
                raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
            snapshot, options = resolve_package(body.category_package, body.auto_edit_options)
            configuration["category_package"] = snapshot
            configuration["auto_edit_options"] = options
            configuration.update(snapshot["settings"])
            # Explicit top-level framing/caption choices remain authoritative.
            for field in ("caption_style", "output_format", "crop_mode"):
                if field in body.model_fields_set:
                    configuration[field] = getattr(body, field)
                    snapshot["settings"][field] = getattr(body, field)
        return job_view(
            jobs.create(
                project_id, body.video_id, owner, idempotency_key, configuration=configuration,
                **({"request_configuration":request_configuration} if request_configuration is not None else {}),
            )
        )

    @app.post("/v1/jobs/{job_id}/cancel", status_code=202)
    def cancel_job(job_id: UUID, owner: UUID = Depends(current_user)):
        """Stops the job at its next checkpoint; the source and earlier revisions are kept."""
        if not jobs.request_cancel(job_id, owner, reason="user"):
            raise DomainError("JOB_NOT_ACTIVE", "Este processamento já terminou.", 409)
        return job_view(jobs.get(job_id, owner))

    @app.get("/v1/jobs/{job_id}")
    def status(job_id: UUID, owner: UUID = Depends(current_user)):
        job = jobs.get(job_id, owner)
        with sessions() as session:
            artifacts = session.scalars(select(MediaArtifact).where(MediaArtifact.job_id == job.id))
            result = job_view(job)
            step = session.scalar(select(JobStep).where(JobStep.job_id == job.id))
            if step:
                result.update(
                    {
                        k: step.checkpoint[k]
                        for k in ("outcome", "clip_count", "observability", "producer")
                        if k in step.checkpoint
                    }
                )
            result["artifacts"] = [
                {
                    "id": a.id,
                    "kind": a.kind,
                    "bytes": a.bytes,
                    "mime_type": a.mime_type,
                    "content_url": f"/v1/artifacts/{a.id}/content",
                }
                for a in artifacts
            ]
        return result

    @app.get("/v1/projects/{project_id}/jobs")
    def project_jobs(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            owned_project(session, project_id, owner)
            results = []
            for job in session.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.project_id == project_id)
                .order_by(ProcessingJob.created_at.desc())
                .limit(100)
            ):
                item = job_view(job)
                step = session.scalar(select(JobStep).where(JobStep.job_id == job.id))
                if step:
                    item.update(
                        {
                            k: step.checkpoint[k]
                            for k in ("outcome", "clip_count", "producer")
                            if k in step.checkpoint
                        }
                    )
                results.append(item)
            return results

    @app.get("/v1/jobs/{job_id}/events")
    def events(job_id: UUID, owner: UUID = Depends(current_user)):
        job = jobs.get(job_id, owner)
        with sessions() as session:
            return [
                {
                    "sequence": e.sequence,
                    "kind": e.kind,
                    "status": e.status,
                    "stage": e.stage,
                    "created_at": e.created_at,
                    "payload": e.payload,
                }
                for e in session.scalars(
                    select(JobEvent)
                    .where(JobEvent.job_id == job.id)
                    .order_by(JobEvent.sequence)
                    .limit(200)
                )
            ]

    @app.get("/v1/artifacts/{artifact_id}/content")
    def content(artifact_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            artifact = session.scalar(
                select(MediaArtifact)
                .join(Project, MediaArtifact.project_id == Project.id)
                .where(MediaArtifact.id == artifact_id, Project.user_id == owner)
            )
            if artifact is None:
                raise DomainError("NOT_FOUND", "Artefato não encontrado.", 404)
            retention.require_available(session, settings, artifact.storage_key)
            if storage.is_remote(artifact.storage_key):
                # Object storage: the browser fetches the bytes directly (short signed URL).
                signed = storage.presign_download(
                    artifact.storage_key, filename=f"{artifact.kind.lower()}-{artifact.id}",
                    content_type=artifact.mime_type, ttl=settings.storage_url_ttl_seconds,
                    owner=str(owner),
                )
                return RedirectResponse(signed.url, status_code=307)
            path = storage.resolve(artifact.storage_key)
            if not path.is_file():
                raise DomainError("ARTIFACT_MISSING", "Artefato indisponível.", 404)
            return FileResponse(
                path,
                media_type=artifact.mime_type,
                filename=f"{artifact.kind.lower()}-{artifact.id}{path.suffix}",
            )

    from backend.api.music import register_music_routes
    from backend.api.uploads import register_upload_routes

    register_upload_routes(app, sessions, storage, settings, video_view)

    register_music_routes(app, sessions, storage, settings)
    register_editorial_routes(app, sessions, jobs)
    register_runtime_routes(app, sessions)
    register_advanced_routes(app, settings)
    register_advanced_timeline_routes(app, sessions)
    register_asset_routes(app, sessions, jobs)
    register_storage_routes(app, sessions, storage)
    register_deletion_routes(app, sessions, storage, jobs)
    from backend.api.editor_tools import register_editor_tool_routes

    register_editor_tool_routes(app, sessions, jobs)
    from backend.api.brand import register_brand_routes

    register_brand_routes(app, sessions)
    from backend.api.system import register_system_routes

    register_system_routes(app, settings)
    from backend.api.models import register_model_routes

    register_model_routes(app, settings)
    from backend.api.accounts import register_account_routes

    register_account_routes(app, settings, sessions)
    from backend.api.administration import register_administration_routes
    from backend.api.billing import register_billing_routes
    from backend.api.marketing import register_marketing_routes
    from backend.api.retention import register_retention_routes

    register_billing_routes(app, settings, sessions)
    register_retention_routes(app, settings, sessions, storage)
    register_administration_routes(app, settings, sessions, storage)
    register_marketing_routes(app, settings, sessions)
    from backend.api.health import register_health_routes

    register_health_routes(app, settings, sessions, storage)
    return app


# Uvicorn's factory option avoids resolving environment variables at import time.
def app():
    return create_app()
