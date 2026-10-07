"""AI B-roll job on the ``generative`` role: a frame of the clip → ComfyUI → normalized asset.

The result is an ordinary EXTERNAL_ASSET (1080x1920, 4 s, verified like any other asset); when the
provider is unavailable the job fails with its reason and the editor keeps the traditional B-roll.
"""

import hashlib
import secrets
import threading
from uuid import UUID, uuid4

from sqlalchemy import func, select

from backend.core.database import make_engine, make_session_factory
from backend.models import Clip, ClipRevision, MediaArtifact, ProcessingJob, Project, Video
from backend.schemas.assets import GenerativeAssetRequest
from backend.services.jobs import JobService
from storage import create_storage
from workers.assets.media import normalize_asset
from workers.assets.transport import AssetError
from workers.generative.catalog import PROVIDERS
from workers.generative.comfy import ComfyClient
from workers.generative.service import GenerativeUnavailable, generate
from workers.generative.workflows import GenerationParameters
from workers.gpu.offload import gpu_usage, start_gpu_accounting
from workers.rendering.media import FFmpegRunner, MediaProbe


def _sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def clip_frame(settings, storage, video, document, frame_us, workspace) -> bytes:
    """PNG of the source frame at ``frame_us`` inside the clip (checksum-verified source)."""
    start_us, end_us = int(document["start_us"]), int(document["end_us"])
    if not 0 <= frame_us < end_us - start_us:
        raise AssetError("GENERATIVE_FRAME_OUTSIDE_CLIP")
    source = storage.materialize(video.storage_key, workspace)
    if _sha256(source) != video.checksum:
        raise AssetError("SOURCE_INTEGRITY")
    runner = FFmpegRunner(settings.ffmpeg_path, settings.ffprobe_path, settings.asset_timeout_seconds)
    metadata = MediaProbe(runner).inspect(source)
    seconds = (metadata["canonical_origin_us"] + start_us + frame_us - (metadata["format_start_us"] or 0)) / 1e6
    output = workspace / f"frame-{uuid4().hex}.png"
    runner._run([runner.ffmpeg_path, "-v", "error", "-nostdin", "-n", "-protocol_whitelist", "file,pipe",
                 "-ss", f"{max(0.0, seconds):.6f}", "-i", str(source), "-frames:v", "1",
                 "-vf", "scale='min(1280,iw)':-2", "-f", "image2", "-c:v", "png", str(output)],
                code="GENERATIVE_FRAME_FAILED", phase="frame")
    content = output.read_bytes()
    if not content.startswith(b"\x89PNG\r\n\x1a\n") or len(content) > 8 * 1024 * 1024:
        raise AssetError("GENERATIVE_FRAME_FAILED")
    return content


def process_generative_job(job_id, settings, *, session_factory=None, client=None, generator=generate,
                           normalizer=normalize_asset):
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
        start_gpu_accounting()  # per job: never carry a previous task's GPU time
        with session_factory() as session:
            configuration = session.get(ProcessingJob, claim.job_id).configuration
            request = GenerativeAssetRequest.model_validate(configuration["generative_request"])
            clip = session.get(Clip, UUID(configuration["clip_id"]))
            if clip is None or clip.project_id != claim.project_id:
                raise AssetError("NOT_FOUND")
            revision = session.scalar(select(ClipRevision).where(ClipRevision.clip_id == clip.id,
                                                                 ClipRevision.revision == clip.current_revision))
            video = session.get(Video, clip.video_id)
            document = dict(revision.document)
        provider = PROVIDERS.get(request.provider)
        if provider is None:
            raise AssetError("PROVIDER_UNKNOWN")
        storage = create_storage(settings)
        workspace = storage.attempt_directory(str(claim.project_id), str(claim.job_id), str(claim.token))
        jobs.checkpoint(claim.job_id, claim.token, {}, stage="GENERATIVE_FRAME", status="ANALYZING", progress=10)
        frame = clip_frame(settings, storage, video, document, request.frame_us, workspace)
        parameters = GenerationParameters(prompt=request.prompt, duration_s=request.duration_s,
                                          seed=secrets.randbelow(2**31))

        def check():
            if lost.is_set():
                raise AssetError("ASSET_LEASE_LOST")

        jobs.checkpoint(claim.job_id, claim.token, {}, stage="GENERATIVE_RENDER", status="RENDERING", progress=30)
        comfy = client or ComfyClient(settings.comfy_url)
        try:
            content = generator(settings, request.provider, parameters, frame, "image/png", client=comfy,
                                max_bytes=settings.asset_max_bytes, check=check)
        except GenerativeUnavailable as exc:
            raise AssetError(exc.code) from None
        candidate = {"kind": "video", "provider": "generative", "generated": True, "generative_provider": provider.id,
                     "license": provider.license, "license_url": provider.license_url, "license_acknowledged": True,
                     "commercial_use": provider.commercial_use, "topic": "generated", "prompt": request.prompt,
                     "seed": parameters.seed, "models": [f"{m.folder}/{m.name}" for m in provider.models],
                     "attribution": f"Gerado localmente · {provider.title}"}
        jobs.checkpoint(claim.job_id, claim.token, {}, stage="GENERATIVE_NORMALIZE", status="RENDERING", progress=85)
        path, metadata = normalizer(content, candidate, workspace, settings, cancelled=lost.is_set)
        if lost.is_set():
            return
        key = jobs.record_storage_key(claim.job_id, claim.token, f"a/{claim.token.hex}/asset-{path.name}")
        if not key:
            return
        stored = storage.copy_from(key, path, settings.asset_max_bytes)

        def quota(session, job):
            session.scalar(select(Project).where(Project.id == claim.project_id).with_for_update())
            count, total = session.execute(
                select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                    MediaArtifact.project_id == claim.project_id, MediaArtifact.kind == "EXTERNAL_ASSET")
            ).one()
            if count > settings.asset_cache_max_items or total > settings.asset_cache_max_bytes:
                raise AssetError("ASSET_CACHE_QUOTA")

        jobs.complete(claim.job_id, claim.token,
                      [{"id": str(uuid4()), "kind": "EXTERNAL_ASSET", "storage_key": stored.key,
                        "checksum": stored.checksum, "bytes": stored.size, "mime_type": "video/mp4",
                        "metadata_json": metadata}],
                      {"outcome": "generative_asset_ready"}, publish=quota, update_video=False,
                      usage=[{"kind": "generative", "amount": 1, "details": {"provider": provider.id}},
                             *gpu_usage()])
    except Exception as exc:
        if claim:
            try:
                jobs.fail(claim.job_id, claim.token,
                          exc.code if isinstance(exc, AssetError) else "GENERATIVE_FAILED",
                          retryable=False, invalidate_video=False)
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
