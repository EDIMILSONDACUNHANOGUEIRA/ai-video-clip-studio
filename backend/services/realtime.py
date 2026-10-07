"""Post-commit invalidations. PostgreSQL is authoritative; pub/sub is best effort."""

import asyncio
import json
import time
from collections import defaultdict
from uuid import UUID

from fastapi import Depends, Request
from itsdangerous import BadSignature, TimestampSigner
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy import event, select
from starlette.responses import StreamingResponse

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import Clip, ClipRevision, ProcessingJob, Project, Video


def channel(project_id):
    return f"studio:project:{UUID(str(project_id))}:updates"


def attach_notifications(sessions, publish):
    @event.listens_for(sessions, "after_flush")
    def collect(session, context):
        changes = session.info.setdefault("studio_updates", defaultdict(set))
        for row in list(session.new) + list(session.dirty) + list(session.deleted):
            resource = None
            project_id = getattr(row, "project_id", None)
            if isinstance(row, ProcessingJob):
                resource = "jobs"
            elif isinstance(row, Video):
                resource = "videos"
            elif isinstance(row, (Clip, ClipRevision)):
                resource = "clips"
                if isinstance(row, ClipRevision):
                    clip = session.get(Clip, row.clip_id)
                    project_id = clip.project_id if clip else None
            if resource and project_id:
                changes[str(project_id)].add(resource)

    @event.listens_for(sessions, "after_commit")
    def committed(session):
        for project_id, resources in session.info.pop("studio_updates", {}).items():
            try:
                publish(project_id, sorted(resources))
            except Exception:
                pass  # The stream's periodic resync recovers missed notifications.

    @event.listens_for(sessions, "after_rollback")
    def rolled_back(session):
        session.info.pop("studio_updates", None)


def enable_notifications(sessions, settings):
    def publish(project_id, resources):
        with Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=0.5, socket_timeout=0.5
        ) as broker:
            broker.publish(channel(project_id), json.dumps({"resources": resources}))

    attach_notifications(sessions, publish)


def encode_event(resources):
    # Invalidation payloads contain no URL, title, transcript, token or filesystem path.
    return f"event: update\ndata: {json.dumps({'resources': sorted(resources)})}\n\n"


async def project_events(
    request, settings, project_id, *, redis_factory=AsyncRedis.from_url, lifetime=None
):
    broker, subscription = None, None
    started = time.monotonic()
    last_sync = started
    try:
        try:
            broker = redis_factory(
                settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
            )
            subscription = broker.pubsub()
            await subscription.subscribe(channel(project_id))
        except Exception:
            if subscription:
                await subscription.aclose()
            subscription = None
        yield encode_event({"jobs", "videos", "clips"})
        while time.monotonic() - started < (
            lifetime if lifetime is not None else min(settings.session_max_age, 540)
        ):
            if await request.is_disconnected():
                break
            message = None
            if subscription:
                try:
                    message = await subscription.get_message(
                        ignore_subscribe_messages=True, timeout=1
                    )
                except Exception:
                    await subscription.aclose()
                    subscription = None
            else:
                await asyncio.sleep(1)
            if message and message.get("type") == "message":
                try:
                    payload = json.loads(message["data"])
                    resources = set(payload["resources"]) & {"jobs", "videos", "clips"}
                    if resources:
                        yield encode_event(resources)
                except (ValueError, TypeError, KeyError):
                    pass
            if time.monotonic() - last_sync >= settings.realtime_resync_seconds:
                yield encode_event({"jobs", "videos", "clips"})
                yield ": keepalive\n\n"
                last_sync = time.monotonic()
    finally:
        if subscription:
            await subscription.aclose()
        if broker:
            await broker.aclose()


def register_realtime_routes(app, sessions):
    slots = asyncio.Semaphore(app.state.settings.realtime_max_connections)

    @app.get("/v1/projects/{project_id}/events/stream")
    async def events(project_id: UUID, request: Request, owner: UUID = Depends(current_user)):
        def authorize():
            with sessions() as session:
                return session.scalar(
                    select(Project.id).where(Project.id == project_id, Project.user_id == owner)
                )

        if await asyncio.to_thread(authorize) is None:
            raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
        if not app.state.settings.realtime_enabled:
            raise DomainError("REALTIME_DISABLED", "Atualizações em tempo real desativadas.", 503)
        lifetime = min(app.state.settings.session_max_age, 540)
        cookie = request.cookies.get("studio_session")
        if cookie:
            try:
                _, signed_at = TimestampSigner(
                    app.state.settings.session_secret.get_secret_value()
                ).unsign(cookie, max_age=app.state.settings.session_max_age, return_timestamp=True)
                lifetime = min(
                    lifetime,
                    max(
                        0, signed_at.timestamp() + app.state.settings.session_max_age - time.time()
                    ),
                )
            except BadSignature:
                lifetime = 0
        try:
            await asyncio.wait_for(slots.acquire(), timeout=0.05)
        except TimeoutError:
            raise DomainError(
                "STREAM_LIMIT", "Limite de conexões de acompanhamento atingido.", 429
            ) from None

        async def bounded_stream():
            try:
                async for notification in project_events(
                    request, app.state.settings, project_id, lifetime=lifetime
                ):
                    yield notification
            finally:
                slots.release()

        # Short connections renew authentication through a fresh GET.
        return StreamingResponse(
            bounded_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"},
        )
