"""External calls run only on the egress worker; publication uses durable leases."""

import hashlib
import json
import threading
from uuid import UUID, uuid4

from sqlalchemy import func, select

from backend.core.database import make_engine, make_session_factory
from backend.models import MediaArtifact, ProcessingJob, Project
from backend.schemas.assets import AssetJobRequest, LocalAssetJobRequest
from backend.services.jobs import JobService
from storage import create_storage
from workers.assets.media import normalize_asset
from workers.assets.providers import provider_for
from workers.assets.transport import AssetError, AssetHTTP


def load_search(storage, row):
    if row.kind != "ASSET_SEARCH" or row.bytes > 128 * 1024:
        raise AssetError("ASSET_SEARCH_INVALID")
    with storage.open(row.storage_key) as stream:
        content = stream.read(128 * 1024 + 1)
    if hashlib.sha256(content).hexdigest() != row.checksum:
        raise AssetError("ASSET_SEARCH_CHANGED")
    return json.loads(content)


def process_asset_job(
    job_id, settings, *, session_factory=None, http=None, normalizer=normalize_asset
):
    engine, thread, claim = None, None, None
    stopped, lost = threading.Event(), threading.Event()
    try:
        if session_factory is None:
            engine = make_engine(settings.database_url.get_secret_value())
            session_factory = make_session_factory(engine, settings=settings)
        jobs = JobService(session_factory, settings)
        claim = jobs.claim(job_id)
        if not claim:
            return

        def heartbeat():
            while not stopped.wait(max(1, settings.job_lease_seconds / 3)):
                try:
                    if not jobs.heartbeat(claim.job_id, claim.token):
                        lost.set()
                        return
                except Exception:
                    lost.set()
                    return

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        with session_factory() as session:
            configuration = session.get(ProcessingJob, claim.job_id).configuration
        if configuration.get("pipeline") == "asset_local":
            request = LocalAssetJobRequest.model_validate(configuration["local_asset_request"])
            storage = create_storage(settings)
            workspace = storage.attempt_directory(
                str(claim.project_id), str(claim.job_id), str(claim.token)
            )
            with session_factory() as session:
                row = session.get(MediaArtifact, UUID(request.source_artifact_id))
                if (
                    not row
                    or row.project_id != claim.project_id
                    or not row.kind.startswith("LOCAL_SOURCE_")
                    or row.metadata_json.get("authorization_declared") is not True
                    or row.metadata_json.get("kind") != request.kind
                    or row.metadata_json.get("topic") != request.topic
                    or row.metadata_json.get("provider") != "local"
                    or row.metadata_json.get("license") != "owned"
                ):
                    raise AssetError("ASSET_MEDIA_INVALID")
                with storage.open(row.storage_key) as stream:
                    content = stream.read(settings.asset_max_bytes + 1)
                if len(content) != row.bytes or hashlib.sha256(content).hexdigest() != row.checksum:
                    raise AssetError("ASSET_CACHE_CHANGED")
                selected = dict(row.metadata_json)
            path, metadata = normalizer(
                content, selected, workspace, settings, cancelled=lost.is_set
            )
            if lost.is_set():
                return
            key = jobs.record_storage_key(claim.job_id, claim.token, f"a/{claim.token.hex}/asset-{path.name}")
            if not key:
                return
            stored = storage.copy_from(key, path, settings.asset_max_bytes)

            def local_quota(session, job):
                session.scalar(
                    select(Project).where(Project.id == claim.project_id).with_for_update()
                )
                count, total = session.execute(
                    select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                        MediaArtifact.project_id == claim.project_id,
                        (MediaArtifact.kind == "EXTERNAL_ASSET")
                        | MediaArtifact.kind.like("LOCAL_SOURCE_%"),
                    )
                ).one()
                if (
                    count > settings.asset_cache_max_items * 2
                    or total > settings.asset_cache_max_bytes
                ):
                    raise AssetError("ASSET_CACHE_QUOTA")

            jobs.complete(
                claim.job_id,
                claim.token,
                [
                    {
                        "id": str(uuid4()),
                        "kind": "EXTERNAL_ASSET",
                        "storage_key": stored.key,
                        "checksum": stored.checksum,
                        "bytes": stored.size,
                        "mime_type": "audio/wav" if request.kind == "sound" else "video/mp4",
                        "metadata_json": metadata,
                    }
                ],
                {"outcome": "local_assets_ready"},
                publish=local_quota,
                update_video=False,
            )
            return
        request = AssetJobRequest.model_validate(configuration["asset_request"])
        storage = create_storage(settings)
        workspace = storage.attempt_directory(
            str(claim.project_id), str(claim.job_id), str(claim.token)
        )
        http = http or AssetHTTP(timeout=settings.asset_timeout_seconds, cancelled=lost.is_set)
        provider = provider_for(settings, request.provider, http)
        jobs.checkpoint(
            claim.job_id, claim.token, {}, stage="ASSET_SEARCH", status="ANALYZING", progress=10
        )
        metadata, kind, mime = {}, "ASSET_SEARCH", "application/json"
        if request.operation == "search":
            candidates = provider.search(request.topic, request.kind)
            # Pexels video -> still image -> empty optional resource; never unrelated media.
            if not candidates and request.provider == "pexels" and request.kind == "video":
                candidates = provider.search(request.topic, "image")
            path = workspace / "search.json"
            path.write_text(json.dumps({"version": 1, "candidates": candidates}), encoding="utf-8")
        else:
            selected = None
            if request.operation == "import":
                with session_factory() as session:
                    row = session.get(MediaArtifact, UUID(request.source_artifact_id))
                    if not row or row.project_id != claim.project_id:
                        raise AssetError("ASSET_SEARCH_INVALID")
                    matches = [
                        c
                        for c in load_search(storage, row)["candidates"]
                        if c["id"] == request.candidate_id
                        and c["provider"] == request.provider
                        and c["topic"] == request.topic
                        and (
                            c["kind"] == request.kind
                            or request.kind == "video"
                            and c["kind"] == "image"
                        )
                    ]
                    if len(matches) != 1:
                        raise AssetError("ASSET_SEARCH_INVALID")
                    selected = matches[0]
                # A cache reference has a separate result artifact; no duplicate media object.
                with session_factory() as session:
                    cached = [
                        a
                        for a in session.scalars(
                            select(MediaArtifact)
                            .where(
                                MediaArtifact.project_id == claim.project_id,
                                MediaArtifact.kind == "EXTERNAL_ASSET",
                            )
                            .limit(settings.asset_cache_max_items)
                        )
                        if a.metadata_json.get("provider") == request.provider
                        and a.metadata_json.get("id") == selected["id"]
                        and a.metadata_json.get("kind") == selected["kind"]
                        and a.metadata_json.get("topic") == selected["topic"]
                        and a.metadata_json.get("license") == selected["license"]
                        and a.metadata_json.get("normalization") == "asset-normalization-v1"
                    ]
                if cached:
                    row = cached[0]
                    with storage.open(row.storage_key) as stream:
                        content = stream.read(row.bytes + 1)
                    if (
                        len(content) != row.bytes
                        or hashlib.sha256(content).hexdigest() != row.checksum
                    ):
                        raise AssetError("ASSET_CACHE_CHANGED")
                    path = workspace / "cache.json"
                    path.write_text(
                        json.dumps({"asset_id": str(row.id), "cache_hit": True}), encoding="utf-8"
                    )
                    kind = "ASSET_RESULT"
                else:
                    content = http.request(
                        selected["download_url"],
                        provider=request.provider,
                        purpose="media",
                        max_bytes=settings.asset_max_bytes,
                    )
            else:
                if not settings.elevenlabs_license_confirmed:
                    raise AssetError("ASSET_LICENSE_REQUIRED")
                # Durable checkpoint precedes the paid call. A lost lease/crash cannot charge twice.
                if claim.checkpoint.get("paid_request_started"):
                    raise AssetError("ASSET_PAID_RESULT_UNCERTAIN")
                if not jobs.checkpoint(claim.job_id, claim.token, {"paid_request_started": True}):
                    return
                content = provider.generate(request.topic, settings.asset_max_bytes)
                selected = {
                    "id": str(claim.job_id),
                    "provider": "elevenlabs",
                    "kind": "sound",
                    "topic": request.topic,
                    "author": "ElevenLabs generated sound",
                    "origin": "https://elevenlabs.io/",
                    "license": "Account terms confirmed by administrator",
                    "license_url": "https://elevenlabs.io/terms-of-use",
                    "quality": "generated",
                    "policy_version": "2026-10-03",
                    "attribution": "ElevenLabs · generated sound",
                }
            if kind != "ASSET_RESULT":
                jobs.checkpoint(
                    claim.job_id,
                    claim.token,
                    {},
                    stage="ASSET_IMPORT",
                    status="DOWNLOADING",
                    progress=55,
                )
                path, metadata = normalizer(
                    content, selected, workspace, settings, cancelled=lost.is_set
                )
                kind, mime = (
                    "EXTERNAL_ASSET",
                    "audio/wav" if selected["kind"] == "sound" else "video/mp4",
                )
        if lost.is_set():
            return
        key = jobs.record_storage_key(claim.job_id, claim.token, f"a/{claim.token.hex}/asset-{path.name}")
        if not key:
            return
        stored = storage.copy_from(
            key,
            path,
            settings.asset_max_bytes,
        )

        def quota(session, job):
            if kind != "EXTERNAL_ASSET":
                return
            session.scalar(select(Project).where(Project.id == claim.project_id).with_for_update())
            count, total = session.execute(
                select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                    MediaArtifact.project_id == claim.project_id,
                    MediaArtifact.kind == "EXTERNAL_ASSET",
                )
            ).one()
            if count > settings.asset_cache_max_items or total > settings.asset_cache_max_bytes:
                raise AssetError("ASSET_CACHE_QUOTA")

        jobs.complete(
            claim.job_id,
            claim.token,
            [
                {
                    "id": str(uuid4()),
                    "kind": kind,
                    "storage_key": stored.key,
                    "checksum": stored.checksum,
                    "bytes": stored.size,
                    "mime_type": mime,
                    "metadata_json": metadata,
                }
            ],
            {"outcome": "assets_ready"},
            publish=quota,
            update_video=False,
        )
    except Exception as exc:
        if claim:
            try:
                jobs.fail(
                    claim.job_id,
                    claim.token,
                    exc.code if isinstance(exc, AssetError) else "ASSET_PROCESSING_FAILED",
                    retryable=False,
                    invalidate_video=False,
                )
            except Exception:
                pass
    finally:
        stopped.set()
        if thread:
            thread.join(timeout=2)
        if claim:
            try:
                jobs.acknowledge_cancel(claim.job_id, claim.token)
            except Exception:
                pass
        if engine:
            engine.dispose()
