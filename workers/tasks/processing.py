import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

from backend.core.database import make_engine, make_session_factory
from backend.core.errors import OPERATIONAL_MEDIA_ERRORS, DomainError
from backend.core.observability import EVENTS as EVENTS_LOGGER
from backend.core.observability import bind, clear
from backend.core.settings import Settings
from backend.models import ProcessingJob, Project, Video
from backend.services import quotas
from backend.services.editorial import publish_editorial
from backend.services.jobs import JobService
from storage import create_storage
from workers.gpu.offload import gpu_usage, start_gpu_accounting
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaPipeline
from workers.scoring.control import AnalysisError
from workers.tasks.editorial import prepare_editorial
from workers.transcription import TranscriptionError


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


EVENTS = logging.getLogger(EVENTS_LOGGER)


def process_job(job_id: str | UUID, settings: Settings, *, session_factory=None):
    """At-least-once task; publication is fenced by the database lease token."""
    engine = None
    try:
        if session_factory is None:
            engine = make_engine(settings.database_url.get_secret_value())
            session_factory = make_session_factory(engine, settings=settings)
        jobs = JobService(session_factory, settings)
        claim = jobs.claim(job_id)
    except Exception:
        # Database recovery handles both unclaimed deliveries and expired leases.
        # Never let database exception text reach Celery's exception logger.
        if engine is not None:
            engine.dispose()
        return
    if claim is None:
        if engine is not None:
            engine.dispose()
        return
    finished = threading.Event()
    lost_lease = threading.Event()

    def heartbeat():
        while not finished.wait(max(1.0, settings.job_lease_seconds / 3)):
            try:
                if not jobs.heartbeat(claim.job_id, claim.lease_token):
                    lost_lease.set()
                    return
            except Exception:
                lost_lease.set()
                return

    thread = threading.Thread(target=heartbeat, daemon=True, name="studio-job-heartbeat")
    thread.start()
    started = time.monotonic()
    deadline = started + settings.execution_timeout
    timings = {}
    active_stage, active_started = "MEDIA_PREPARATION", started
    validated_source = False
    outcome_status = "failed"
    try:
        storage = create_storage(settings)
        with session_factory() as session:
            video = session.get(Video, claim.video_id)
            if video is None or video.project_id != claim.project_id:
                raise MediaError("SOURCE_MISSING", "Fonte de vídeo indisponível.")
            source_key = video.storage_key
            expected_hash = video.checksum
            job_row = session.get(ProcessingJob, claim.job_id)
            configuration, owner_id = dict(job_row.configuration), job_row.owner_id
            project_config = dict(session.get(Project, claim.project_id).config)
            original_metadata = dict(video.media_metadata)
        mode = configuration.get("pipeline", "media_preparation")
        bind(job_id=claim.job_id, project_id=claim.project_id, user_id=owner_id, phase=mode,
             worker=os.environ.get("STUDIO_WORKER_ROLE", "all"))
        # Per job: GPU seconds spent, and whether the owner's plan still allows GPU time.
        start_gpu_accounting(allowed=quotas.allows(session_factory, settings, owner_id, "gpu_seconds"))
        workspace = storage.attempt_directory(
            str(claim.project_id), str(claim.job_id), str(claim.lease_token)
        )
        # Local storage returns the stored file itself; object storage copies it into the attempt.
        try:
            source = storage.materialize(source_key, workspace.parent)
        except (FileNotFoundError, DomainError):
            source = None
        if source is None or not source.is_file() or checksum(source) != expected_hash:
            raise MediaError(
                "SOURCE_INTEGRITY", "A fonte de vídeo não passou pela verificação de integridade."
            )
        runner = FFmpegRunner(
            settings.ffmpeg_path,
            settings.ffprobe_path,
            settings.media_timeout_seconds,
            cpu_threads=settings.media_cpu_threads,
        )
        pipeline = MediaPipeline(
            runner,
            max_duration_seconds=settings.max_duration_seconds,
            max_width=settings.max_video_width,
            max_height=settings.max_video_height,
            preparation_timeout_seconds=settings.media_preparation_timeout_seconds,
        )
        last_update = 0.0

        def update(stage, percent, status=None):
            nonlocal active_stage, active_started
            now = time.monotonic()
            if stage != active_stage:
                timings[active_stage] = round(
                    timings.get(active_stage, 0) + now - active_started, 3
                )
                active_stage, active_started = stage, now
            if lost_lease.is_set():
                raise MediaAbort("LEASE_LOST", "A tentativa foi substituída por outra execução.")
            if time.monotonic() > deadline:
                raise MediaAbort("JOB_TIMEOUT", "A execução excedeu seu orçamento de tempo.")
            if not jobs.checkpoint(
                claim.job_id,
                claim.lease_token,
                {"phase": stage},
                progress=percent,
                stage=stage,
                status=status,
            ):
                lost_lease.set()
                raise MediaAbort("LEASE_LOST", "A tentativa foi substituída por outra execução.")

        def progress(event: dict):
            nonlocal last_update
            if lost_lease.is_set():
                raise MediaAbort("LEASE_LOST", "A tentativa foi substituída por outra execução.")
            now = time.monotonic()
            if now - last_update < 1 and not event.get("complete"):
                return
            last_update = now
            phases = {
                "source_validation": ("SOURCE_VALIDATION", 5, 25),
                "audio": ("AUDIO_EXTRACTION", 25, 35),
                "audio_validation": ("AUDIO_VALIDATION", 35, 40),
                "proxy": ("PROXY_ENCODING", 40, 90),
                "proxy_validation": ("PROXY_VALIDATION", 90, 99),
            }
            stage, lower, upper = phases.get(event.get("phase"), ("MEDIA_PREPARATION", 5, 9))
            ratio = (
                1
                if event.get("complete")
                else min(
                    1, max(0, event.get("processed_us", 0) / max(1, event.get("duration_us", 1)))
                )
            )
            percent = lower + int((upper - lower) * ratio)
            if mode != "media_preparation":
                percent = 5 + int((percent - 5) * 4 / 94)
            update(stage, percent)

        runner.total_deadline = deadline
        if mode == "render":
            if not original_metadata.get("duration_us"):
                raise MediaError(
                    "SOURCE_METADATA_MISSING", "A fonte precisa de validação anterior."
                )
            result = {"source_metadata": original_metadata, "timeline": {}, "artifacts": []}
        else:
            result = pipeline.prepare(source, workspace, progress=progress)
        validated_source = True
        if lost_lease.is_set():
            return
        editorial = {}
        outcome = {}
        items = result["artifacts"]
        if mode != "media_preparation":
            items, editorial, outcome = prepare_editorial(
                source,
                workspace,
                result,
                configuration,
                project_config,
                settings,
                session_factory,
                video_id=claim.video_id,
                storage=storage,
                update=update,
                cancelled=lost_lease.is_set,
                deadline=deadline,
                job_id=claim.job_id,
            )
        artifacts = []
        for item in items:
            if time.monotonic() > deadline:
                raise MediaAbort("JOB_TIMEOUT", "A execução excedeu seu orçamento de tempo.")
            kind = item["kind"].upper()
            path = Path(item["path"])
            if not path.resolve().is_relative_to(workspace.resolve()):
                raise MediaError("ARTIFACT_INVALID", "Artefato de mídia inválido.")
            key = jobs.record_storage_key(claim.job_id, claim.token, f"artifacts/{uuid4().hex}{path.suffix}")
            if not key:
                raise MediaAbort("LEASE_LOST", "A tentativa foi interrompida.")
            obj = storage.copy_from(key, path, settings.max_upload_bytes)
            artifacts.append(
                {
                    "id": item.get("id") or str(uuid4()),
                    "kind": kind,
                    "storage_key": obj.key,
                    "checksum": obj.checksum,
                    "bytes": obj.size,
                    "mime_type": item["mime_type"],
                    "metadata_json": item["metadata"],
                }
            )
        if lost_lease.is_set():
            raise MediaAbort("LEASE_LOST", "A tentativa foi substituída por outra execução.")
        if time.monotonic() > deadline:
            raise MediaAbort("JOB_TIMEOUT", "A execução excedeu seu orçamento de tempo.")
        now = time.monotonic()
        timings[active_stage] = round(timings.get(active_stage, 0) + now - active_started, 3)
        usage = [*gpu_usage()]
        if mode == "render":
            usage.append({"kind": "cpu_render", "amount": now - started, "details": {"pipeline": mode}})
        jobs.complete(
            claim.job_id,
            claim.lease_token,
            artifacts=artifacts,
            checkpoint={
                "source_metadata": result["source_metadata"],
                "timeline": result["timeline"],
                "scope": mode,
                "observability": {
                    "elapsed_seconds": round(now - started, 3),
                    "stage_seconds": timings,
                    "artifact_count": len(artifacts),
                    "artifact_bytes": sum(a["bytes"] for a in artifacts),
                },
                **outcome,
            },
            publish=(lambda session, job: publish_editorial(session, job, editorial))
            if editorial
            else None,
            usage=usage,
        )
        outcome_status = "completed"
    except (MediaError, TranscriptionError, AnalysisError, DomainError) as exc:
        outcome_status = f"failed:{exc.code.upper()}"[:60]
        if exc.code != "LEASE_LOST":
            try:
                jobs.fail(
                    claim.job_id,
                    claim.lease_token,
                    exc.code.upper(),
                    retryable=False,
                    invalidate_video=not validated_source
                    and exc.code.upper() not in OPERATIONAL_MEDIA_ERRORS,
                )
            except Exception:
                pass  # Reconciliation recovers the lease after a database outage.
    except Exception:
        # Detailed third-party errors may contain paths/DSNs; persist a safe code only.
        try:
            jobs.fail(
                claim.job_id,
                claim.lease_token,
                "PROCESSING_FAILED",
                retryable=False,
                invalidate_video=not validated_source,
            )
        except Exception:
            pass  # Expired lease reconciliation handles a database outage.
    finally:
        EVENTS.info("job finished", extra={"status": outcome_status,
                                           "duration_ms": int((time.monotonic() - started) * 1000)})
        clear()
        finished.set()
        thread.join(timeout=5)
        try:
            jobs.acknowledge_cancel(claim.job_id, claim.token)
        except Exception:
            pass
        if engine is not None:
            engine.dispose()
