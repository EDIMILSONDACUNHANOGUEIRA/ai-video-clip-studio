"""Short transactions, durable retries, and lease-fenced state transitions."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.errors import OPERATIONAL_MEDIA_ERRORS, DomainError
from backend.models import (
    JobEvent,
    JobStep,
    MediaArtifact,
    OutboxEvent,
    ProcessingJob,
    Project,
    User,
    Video,
    utcnow,
)
from storage.keys import object_key

PROCESSING_STAGE = "MEDIA_PROCESSING"


def cancel_message(job) -> str:
    if (job.configuration or {}).get("cancel_reason") == "user":
        return "Processamento cancelado por você. A fonte e as versões anteriores foram preservadas."
    return "Processamento cancelado para exclusão solicitada."
IDEMPOTENCY_ROUTE = "CREATE_PROCESSING_JOB"
PUBLIC_FAILURE_MESSAGE = "Não foi possível concluir o processamento técnico da mídia."


def failure_message(job, code):
    if code == "MEDIA_TIMEOUT":
        return "A preparação atingiu o limite de tempo. O vídeo original foi preservado; você pode tentar gerar os cortes novamente."
    if code == "JOB_TIMEOUT":
        return "O processamento atingiu o limite de tempo. A fonte e as versões anteriores foram preservadas; você pode tentar novamente."
    if code in {"AI_REVIEW_COMPILATION_REJECTED", "AI_REVIEW_RENDER_REJECTED"}:
        return "A revisão técnica encontrou uma inconsistência na edição. A versão anterior foi preservada."
    if job.configuration.get("pipeline", "").startswith("asset_"):
        return {
            "ASSET_PROVIDER_DISABLED": "O provedor de recursos está desativado.",
            "ASSET_KEY_REQUIRED": "Configure a chave do provedor no .env privado e reinicie o worker de downloads.",
            "ASSET_RATE_LIMIT": "Limite do provedor atingido. Tente mais tarde.",
            "ASSET_TOO_LARGE": "O recurso excede o limite de tamanho.",
            "ASSET_CACHE_QUOTA": "Limite de recursos deste projeto atingido.",
            "ASSET_LICENSE_REQUIRED": "Os direitos de uso da conta ainda não foram confirmados.",
            "ASSET_PAID_RESULT_UNCERTAIN": "A geração paga foi iniciada, mas o resultado não foi confirmado. Consulte a conta antes de tentar outra geração.",
        }.get(code, "Não foi possível preparar o recurso opcional. Você pode editar sem ele.")
    if job.configuration.get("pipeline") != "download":
        return PUBLIC_FAILURE_MESSAGE
    return {
        "VIDEO_IMPORTS_DISABLED": "A importação por link está desativada nesta instalação.",
        "DOWNLOAD_TOO_LARGE": "O vídeo excede o limite de tamanho permitido.",
        "DOWNLOAD_DURATION_LIMIT": "O vídeo excede o limite de duração permitido.",
        "LIVE_NOT_SUPPORTED": "A importação de transmissões ao vivo não está disponível.",
        "DOWNLOAD_TIMEOUT": "O download excedeu o tempo permitido.",
        "NETWORK_TARGET_DENIED": "O destino de rede do vídeo foi bloqueado.",
        "IMPORT_STORAGE_FAILED": "Não foi possível salvar o vídeo importado.",
    }.get(
        code,
        "Não foi possível baixar o vídeo. Verifique se o link é público e se a rede está disponível.",
    )


def as_uuid(value: UUID | str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise DomainError("INVALID_ID", "Identificador inválido.", status_code=422) from exc


def json_document(value: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (ValueError, TypeError) as exc:
        raise DomainError("INVALID_CHECKPOINT", "Metadados inválidos.", status_code=422) from exc


@dataclass(frozen=True)
class JobClaim:
    job_id: UUID
    project_id: UUID
    video_id: UUID
    stage: str
    lease_token: UUID
    attempt: int
    checkpoint: dict[str, Any]
    lease_expires_at: datetime

    @property
    def token(self) -> UUID:
        return self.lease_token


class JobService:
    def __init__(self, session_factory, settings) -> None:
        self.session_factory = session_factory
        self.settings = settings

    def _idem(self, session: Session, owner_id: UUID, key: str) -> ProcessingJob | None:
        return session.scalar(
            select(ProcessingJob).where(
                ProcessingJob.owner_id == owner_id,
                ProcessingJob.idempotency_route == IDEMPOTENCY_ROUTE,
                ProcessingJob.idempotency_key == key,
            )
        )

    def _same_payload(self, job: ProcessingJob, payload_hash: str) -> ProcessingJob:
        if job.payload_hash != payload_hash:
            raise DomainError(
                "IDEMPOTENCY_CONFLICT",
                "A chave já foi usada com outra solicitação.",
                status_code=409,
            )
        return job

    def _event(
        self, session: Session, job: ProcessingJob, kind: str, payload: dict | None = None
    ) -> None:
        job.event_sequence += 1
        session.add(
            JobEvent(
                job_id=job.id,
                sequence=job.event_sequence,
                kind=kind,
                status=job.status,
                stage=job.stage,
                payload=payload or {},
            )
        )

    def _enqueue(self, session: Session, job: ProcessingJob, available_at: datetime) -> None:
        session.add(
            OutboxEvent(
                job_id=job.id,
                idempotency_key=f"job:{job.id}:attempt:{job.attempts + 1}",
                next_attempt_at=available_at,
            )
        )

    def create(
        self,
        project_id,
        video_id,
        owner_id,
        idempotency_key: str,
        *,
        configuration: dict | None = None,
        precondition=None,
        request_configuration=None,
    ) -> ProcessingJob:
        project_id, video_id, owner_id = map(as_uuid, (project_id, video_id, owner_id))
        if not isinstance(idempotency_key, str) or not re.fullmatch(
            r"[!-~]{1,128}", idempotency_key
        ):
            raise DomainError(
                "INVALID_IDEMPOTENCY_KEY",
                "Informe uma chave de idempotência válida.",
                status_code=422,
            )
        configuration = json_document(configuration or {})
        if configuration.get("auto_edit_options") is not None:
            from backend.schemas.editing import EditingOptions

            if configuration.get("pipeline") != "clips":
                raise DomainError(
                    "AUTO_EDIT_PIPELINE_INVALID", "Gere cortes para usar edição automática.", 422
                )
            try:
                configuration["auto_edit_options"] = EditingOptions.model_validate(
                    configuration["auto_edit_options"]
                ).model_dump(mode="json")
            except ValueError:
                raise DomainError(
                    "AUTO_EDIT_OPTIONS_INVALID", "Opções de edição inválidas.", 422
                ) from None
        payload = {"project_id": str(project_id), "video_id": str(video_id)}
        identity_configuration = configuration if request_configuration is None else json_document(request_configuration)
        if identity_configuration:
            payload["configuration"] = identity_configuration
        payload_hash = hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        try:
            with self.session_factory.begin() as session:
                existing = self._idem(session, owner_id, idempotency_key)
                if existing is not None:
                    return self._same_payload(existing, payload_hash)
                # Serialize quota admission for this owner, not for every user.
                owner = session.scalar(select(User).where(User.id == owner_id).with_for_update())
                if owner is None:
                    raise DomainError("NOT_FOUND", "Usuário não encontrado.", status_code=404)
                if session.get_bind().dialect.name == "sqlite":
                    session.execute(
                        update(User).where(User.id == owner_id).values(created_at=User.created_at)
                    )
                existing = self._idem(session, owner_id, idempotency_key)
                if existing is not None:
                    return self._same_payload(existing, payload_hash)
                project = session.scalar(
                    select(Project)
                    .where(Project.id == project_id, Project.user_id == owner_id)
                    .with_for_update()
                )
                if project and project.config.get("deletion_pending"):
                    raise DomainError(
                        "DELETION_PENDING", "A exclusão deste projeto está em andamento.", 409
                    )
                if project is not None and configuration.get("pipeline") == "download":
                    count = session.scalar(
                        select(func.count())
                        .select_from(Video)
                        .where(Video.project_id == project_id)
                    )
                    if count >= 20:
                        raise DomainError(
                            "VIDEO_QUOTA", "Limite de vídeos por projeto atingido.", 429
                        )
                    session.add(
                        Video(
                            id=video_id,
                            project_id=project_id,
                            storage_key=object_key(getattr(self.settings, "key_layout", "flat"), f"sources/{video_id.hex}.mp4",
                                                   user_id=owner_id, project_id=project_id),
                            checksum="0" * 64,
                            bytes=0,
                            mime_type="video/mp4",
                            original_name="video-importado.mp4",
                            status="QUARANTINED",
                            media_metadata={
                                "upload_complete": False,
                                "authorization_declared": True,
                            },
                        )
                    )
                    session.flush()
                video = session.scalar(
                    select(Video).where(Video.id == video_id, Video.project_id == project_id)
                )
                if project is None or video is None:
                    raise DomainError(
                        "NOT_FOUND", "Projeto ou vídeo não encontrado.", status_code=404
                    )
                if precondition is not None:
                    precondition(session)
                if video.status == "FAILED" and video.error_code not in OPERATIONAL_MEDIA_ERRORS:
                    raise DomainError(
                        "VIDEO_NOT_PROCESSABLE",
                        "O vídeo foi rejeitado na validação.",
                        status_code=409,
                    )
                active = session.scalar(
                    select(func.count())
                    .select_from(ProcessingJob)
                    .where(
                        ProcessingJob.owner_id == owner_id,
                        ProcessingJob.status.not_in(("COMPLETED", "FAILED")),
                    )
                )
                if active >= getattr(self.settings, "max_pending_jobs", 5) and not (self.settings.is_cloud and owner.role == "admin"):
                    raise DomainError(
                        "JOB_QUOTA_EXCEEDED",
                        "Limite de processamentos em andamento atingido.",
                        status_code=429,
                    )
                # Plan limits (cloud mode only), under the same owner lock as the count above.
                self._admit_plan(session, owner_id, configuration.get("pipeline"))
                from backend.services import quotas, retention

                retention.require_available(session, self.settings, video.storage_key)
                if configuration.get("pipeline") == "clips":
                    quotas.require_video_admission(session, self.settings, owner_id, video_id)
                if configuration.get("pipeline") in {"clips", "render"}:
                    if quotas.free_watermark(session, self.settings, owner_id):
                        configuration["commercial_watermark"] = True
                    else:
                        configuration.pop("commercial_watermark", None)
                if video.status == "FAILED":
                    # An explicit new request retries historical operational failures.
                    # Quarantine still requires checksum/probe/full decode before READY.
                    video.status = "QUARANTINED"
                    video.error_code = None
                job = ProcessingJob(
                    id=uuid4(),
                    project_id=project_id,
                    video_id=video_id,
                    owner_id=owner_id,
                    idempotency_route=IDEMPOTENCY_ROUTE,
                    idempotency_key=idempotency_key,
                    payload_hash=payload_hash,
                    configuration=configuration,
                    auto_edit_status=(
                        "waiting_generation"
                        if configuration.get("auto_edit_options") is not None
                        else None
                    ),
                    status="PENDING",
                    stage=PROCESSING_STAGE,
                    attempts=0,
                    progress=0,
                    event_sequence=0,
                )
                session.add(job)
                session.flush()
                session.add(JobStep(job_id=job.id, stage=PROCESSING_STAGE, status="PENDING"))
                self._event(session, job, "CREATED")
                self._enqueue(session, job, utcnow())
                session.flush()
                return job
        except IntegrityError:
            # A concurrent request may have committed the same owner/route/key.
            with self.session_factory() as session:
                existing = self._idem(session, owner_id, idempotency_key)
                if existing is not None:
                    return self._same_payload(existing, payload_hash)
            raise

    def _admit_plan(self, session, owner_id, pipeline):
        from backend.services import quotas

        if pipeline == "render":
            quotas.require(session, self.settings, owner_id, "cpu_render_seconds")
        elif pipeline == "asset_generative":
            quotas.require(session, self.settings, owner_id, "generative_jobs")
        elif pipeline == "download" or (pipeline or "").startswith("asset_"):
            quotas.require(session, self.settings, owner_id, "storage_bytes")

    def get(self, job_id, owner_id) -> ProcessingJob:
        with self.session_factory() as session:
            job = session.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.id == as_uuid(job_id),
                    ProcessingJob.owner_id == as_uuid(owner_id),
                )
            )
            if job is None:
                raise DomainError("NOT_FOUND", "Processamento não encontrado.", status_code=404)
            return job

    def claim(self, job_id) -> JobClaim | None:
        now = utcnow()
        token = uuid4()
        lease_end = now + timedelta(seconds=self.settings.job_lease_seconds)
        with self.session_factory.begin() as session:
            job = session.scalar(
                select(ProcessingJob)
                .where(
                    ProcessingJob.id == as_uuid(job_id),
                    ProcessingJob.status == "PENDING",
                    ProcessingJob.available_at <= now,
                    ProcessingJob.attempts < self.settings.max_job_attempts,
                )
                .with_for_update()
            )
            if job is None:
                return None
            if job.configuration.get("cancel_requested"):
                return None
            result = session.execute(
                update(JobStep)
                .where(
                    JobStep.job_id == job.id,
                    JobStep.stage == PROCESSING_STAGE,
                    JobStep.status == "PENDING",
                    JobStep.attempts < self.settings.max_job_attempts,
                )
                .values(
                    status="RUNNING",
                    lease_token=token,
                    lease_expires_at=lease_end,
                    heartbeat_at=now,
                    attempts=JobStep.attempts + 1,
                )
            )
            if result.rowcount != 1:
                return None
            step = session.scalar(
                select(JobStep).where(JobStep.job_id == job.id, JobStep.stage == PROCESSING_STAGE)
            )
            job.attempts += 1
            job.status = (
                "DOWNLOADING" if job.configuration.get("pipeline") == "download" else "ANALYZING"
            )
            job.stage = PROCESSING_STAGE
            job.updated_at = now
            job.error_code = job.error_message = None
            self._event(session, job, "CLAIMED", {"attempt": job.attempts})
            step.workspace_keys = [*(step.workspace_keys or []), f"attempts/{token.hex}/workspace"]
            step.active_tokens = [*(step.active_tokens or []), str(token)]
            session.flush()
            return JobClaim(
                job.id,
                job.project_id,
                job.video_id,
                job.stage,
                token,
                job.attempts,
                dict(step.checkpoint),
                lease_end,
            )

    def _fenced(
        self, session: Session, job_id, token, now: datetime
    ) -> tuple[ProcessingJob, JobStep] | None:
        # All state operations lock the job before the step to avoid lock inversion.
        job = session.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.id == as_uuid(job_id),
                ProcessingJob.status.not_in(("PENDING", "COMPLETED", "FAILED")),
            )
            .with_for_update()
        )
        if job is None:
            return None
        if job.configuration.get("cancel_requested"):
            return None
        # Acquiring the job lock can wait past expiry; fence with a fresh clock.
        now = max(now, utcnow())
        result = session.execute(
            update(JobStep)
            .where(
                JobStep.job_id == job.id,
                JobStep.stage == PROCESSING_STAGE,
                JobStep.status == "RUNNING",
                JobStep.lease_token == as_uuid(token),
                JobStep.lease_expires_at > now,
            )
            .values(heartbeat_at=now)
        )
        if result.rowcount != 1:
            return None
        step = session.scalar(
            select(JobStep).where(JobStep.job_id == job.id, JobStep.stage == PROCESSING_STAGE)
        )
        return job, step

    def heartbeat(self, job_id, token) -> bool:
        now = utcnow()
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, now)
            if state is None:
                return False
            job, step = state
            now = step.heartbeat_at
            step.lease_expires_at = now + timedelta(seconds=self.settings.job_lease_seconds)
            job.updated_at = now
            return True

    def request_cancel(self, job_id, owner_id, *, reason: str = "deletion") -> bool:
        """``reason`` is "deletion" (deletion flow) or "user" (the Cancelar button)."""
        # A completed base job can still own an active automatic editing workflow.
        # Delegate before opening a write transaction, keeping the same project/parent
        # lock order and including children admitted after a deletion preview snapshot.
        parent = self.get(job_id, owner_id)
        if parent.auto_edit_status:
            from backend.services.auto_edit import AutoEditCoordinator

            AutoEditCoordinator(self.session_factory, self, self.settings).cancel(
                parent.id, as_uuid(owner_id), cancel_generation=True
            )
            return True
        with self.session_factory.begin() as session:
            job = session.scalar(
                select(ProcessingJob)
                .where(
                    ProcessingJob.id == as_uuid(job_id), ProcessingJob.owner_id == as_uuid(owner_id)
                )
                .with_for_update()
            )
            if not job:
                raise DomainError("NOT_FOUND", "Job não encontrado.", 404)
            return self.request_cancel_locked(session, job, reason=reason)

    def request_cancel_locked(self, session, job, *, reason: str = "deletion"):
        """Persist cancellation inside an existing transaction with an owned, locked job."""
        steps = list(
            session.scalars(select(JobStep).where(JobStep.job_id == job.id).with_for_update())
        )
        tokens = [token for step in steps for token in (step.active_tokens or [])]
        if job.auto_edit_status in {"waiting_generation", "queued", "editing"}:
            job.auto_edit_status = "cancelled"
            job.updated_at = utcnow()
            self._event(session, job, "AUTO_EDIT_CANCELLED")
        if job.status in {"COMPLETED", "FAILED"} and not tokens:
            return False
        job.configuration = {
            **job.configuration,
            "cancel_requested": True,
            "cancel_acknowledged": not tokens,
            "cancel_reason": "user" if reason == "user" else "deletion",
        }
        if job.status == "PENDING":
            job.status = "FAILED"
            job.error_code = "CANCELLED_BY_USER"
            job.error_message = cancel_message(job)
            for step in steps:
                step.status = "FAILED"
        self._event(session, job, "CANCEL_REQUESTED")
        return True

    def acknowledge_cancel(self, job_id, token):
        """Called only after the worker stopped its subprocesses and filesystem writes."""
        with self.session_factory.begin() as session:
            job = session.scalar(
                select(ProcessingJob).where(ProcessingJob.id == as_uuid(job_id)).with_for_update()
            )
            if not job:
                return
            steps = list(
                session.scalars(select(JobStep).where(JobStep.job_id == job.id).with_for_update())
            )
            acknowledged = str(as_uuid(token))
            if not any(acknowledged in (step.active_tokens or []) for step in steps):
                return
            for step in steps:
                step.active_tokens = [t for t in (step.active_tokens or []) if t != acknowledged]
            if not job.configuration.get("cancel_requested") or any(
                step.active_tokens for step in steps
            ):
                return
            if job.status == "COMPLETED":
                # Publication already committed. The finally/ACK only confirms that all
                # remaining writers stopped; cancellation must not relabel a valid export.
                job.configuration = {**job.configuration, "cancel_acknowledged": True}
                self._event(session, job, "CANCEL_ACKNOWLEDGED")
                return
            for step in steps:
                step.status = "FAILED"
                step.lease_token = step.lease_expires_at = None
            job.status = "FAILED"
            job.error_code = "CANCELLED_BY_USER"
            job.error_message = cancel_message(job)
            job.configuration = {**job.configuration, "cancel_acknowledged": True}
            self._event(session, job, "CANCEL_ACKNOWLEDGED")

    def record_storage_key(self, job_id, token, key):
        """Record generated outputs before writing, so failed publication leaves ownership.

        ``key`` is the historical name; the returned key is where to write it (under the owner's
        prefix with the "user" layout, docs/CLOUD_MODE.md), or ``None`` once the lease is lost."""
        token = as_uuid(token)
        allowed = (
            re.fullmatch(r"artifacts/[a-f0-9]{32}\.[a-z0-9]{1,8}", key)
            or re.fullmatch(rf"a/{token.hex}/asset-[a-z0-9.-]{{1,64}}", key)
            or re.fullmatch(rf"sources/[a-f0-9]{{32}}/{token.hex}\.mp4", key)
        )
        if not allowed:
            raise DomainError("ARTIFACT_INVALID", "Chave gerada inválida.", 422)
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, utcnow())
            if state is None:
                return None
            job, step = state
            if len(step.workspace_keys or []) >= 1024:
                raise DomainError("ARTIFACT_LIMIT", "Limite de artefatos atingido.", 422)
            final = object_key(getattr(self.settings, "key_layout", "flat"), key, user_id=job.owner_id, project_id=job.project_id)
            step.workspace_keys = [*(step.workspace_keys or []), final]
            return final

    def checkpoint(
        self,
        job_id,
        token,
        data: dict[str, Any],
        progress: int | None = None,
        stage: str | None = None,
        status: str | None = None,
    ) -> bool:
        data = json_document(data)
        if progress is not None and (
            not isinstance(progress, int) or isinstance(progress, bool) or not 0 <= progress < 100
        ):
            raise DomainError("INVALID_PROGRESS", "Progresso inválido.", status_code=422)
        if stage is not None and not re.fullmatch(r"[A-Z0-9_:-]{1,80}", stage):
            raise DomainError("INVALID_STAGE", "Etapa inválida.", status_code=422)
        if status is not None and status not in {
            "DOWNLOADING",
            "ANALYZING",
            "TRANSCRIBING",
            "SELECTING",
            "EDITING",
            "RENDERING",
        }:
            raise DomainError("INVALID_STATUS", "Estado inválido.", status_code=422)
        now = utcnow()
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, now)
            if state is None:
                return False
            job, step = state
            step.checkpoint = {**step.checkpoint, **data}
            if progress is not None:
                job.progress = max(job.progress, progress)
            if stage is not None:
                job.stage = stage
            if status is not None:
                job.status = status
            job.updated_at = now
            self._event(session, job, "CHECKPOINT", {"progress": job.progress})
            return True

    def complete_import(self, job_id, token, stored) -> bool:
        """Publish the downloaded source atomically, only under the current lease."""
        now = utcnow()
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, now)
            if state is None:
                return False
            job, step = state
            if (
                job.configuration.get("pipeline") != "download"
                or stored.size <= 0
                or not re.fullmatch(r"[0-9a-f]{64}", stored.checksum)
            ):
                raise DomainError("INVALID_IMPORT", "Importação inválida.", 422)
            video = session.get(Video, job.video_id)
            video.storage_key, video.checksum, video.bytes = (
                stored.key,
                stored.checksum,
                stored.size,
            )
            video.media_metadata = {
                "upload_complete": True,
                "authorization_declared": True,
                "imported": True,
            }
            video.status = "QUARANTINED"  # Existing FFprobe validation remains mandatory.
            video.error_code = None
            step.status = "COMPLETED"
            step.lease_token = step.lease_expires_at = None
            step.checkpoint = {"phase": "DOWNLOAD_COMPLETE"}
            job.status, job.stage, job.progress = "COMPLETED", "DOWNLOAD_COMPLETE", 100
            job.updated_at = now
            self._event(session, job, "COMPLETED", {"bytes": stored.size})
            from backend.services.retention import register_new

            register_new(session, self.settings, video, job.owner_id, now=now, new_publication=True)
            return True

    def complete(
        self,
        job_id,
        token,
        artifacts: list[dict[str, Any]] | None = None,
        checkpoint: dict[str, Any] | None = None,
        publish=None,
        update_video: bool = True,
        usage: list[dict[str, Any]] | None = None,
    ) -> bool:
        """``usage`` (render/GPU seconds, generative jobs) is recorded in this same fenced
        transaction, so only the attempt that publishes is ever counted."""
        now = utcnow()
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, now)
            if state is None:
                return False
            job, step = state
            if not artifacts:
                raise DomainError(
                    "MISSING_ARTIFACTS", "A conclusão exige artefatos verificados.", status_code=422
                )
            checkpoint = json_document(checkpoint or {})
            merged = {**step.checkpoint, **checkpoint}
            kinds: set[str] = set()
            for item in artifacts:
                kind = item.get("kind", "")
                checksum = item.get("checksum", "")
                if (
                    kind in kinds
                    or not re.fullmatch(r"[A-Z0-9_]{1,40}", kind)
                    or not re.fullmatch(r"[0-9a-f]{64}", checksum)
                ):
                    raise DomainError(
                        "INVALID_ARTIFACT", "Referência de artefato inválida.", status_code=422
                    )
                kinds.add(kind)
                if (
                    not isinstance(item.get("bytes"), int)
                    or isinstance(item["bytes"], bool)
                    or item["bytes"] <= 0
                ):
                    raise DomainError(
                        "INVALID_ARTIFACT", "Referência de artefato inválida.", status_code=422
                    )
                session.add(
                    MediaArtifact(
                        id=as_uuid(item["id"]) if item.get("id") else uuid4(),
                        job_id=job.id,
                        project_id=job.project_id,
                        kind=kind,
                        storage_key=item["storage_key"],
                        checksum=checksum,
                        bytes=item["bytes"],
                        mime_type=item["mime_type"],
                        metadata_json=json_document(item.get("metadata_json", {})),
                    )
                )
            if update_video:
                video = session.get(Video, job.video_id)
                source_metadata = merged.get("source_metadata", {})
                duration = source_metadata.get(
                    "duration_us", merged.get("duration_us", video.duration_us)
                )
                if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
                    raise DomainError(
                        "INVALID_MEDIA_METADATA", "Duração de mídia inválida.", status_code=422
                    )
                video.duration_us = duration
                video.media_metadata = {**video.media_metadata, **json_document(source_metadata)}
                video.status = "READY"
                video.error_code = None
            session.flush()
            if publish is not None:
                publish(session, job)
            from backend.services.retention import register_new

            for artifact in session.scalars(select(MediaArtifact).where(MediaArtifact.job_id == job.id)):
                register_new(session, self.settings, artifact, job.owner_id, now=now)
            if usage:
                from backend.services import quotas

                for item in usage:
                    quotas.record(session, job.owner_id, item["kind"], item["amount"],
                                  project_id=job.project_id, job_id=job.id, details=item.get("details"))
            step.checkpoint = merged
            step.status = "COMPLETED"
            step.lease_token = step.lease_expires_at = None
            job.status = "COMPLETED"
            job.stage = "DONE"
            job.progress = 100
            job.updated_at = now
            self._event(session, job, "COMPLETED", {"artifact_count": len(artifacts)})
            return True

    def _retry(self, session: Session, job: ProcessingJob, step: JobStep, now: datetime) -> None:
        seconds = min(
            3600, self.settings.retry_base_seconds * 2 ** max(0, min(job.attempts - 1, 10))
        )
        job.status = "PENDING"
        job.available_at = now + timedelta(seconds=seconds)
        job.updated_at = now
        step.status = "PENDING"
        step.lease_token = step.lease_expires_at = None
        self._enqueue(session, job, job.available_at)
        self._event(session, job, "RETRY_SCHEDULED", {"attempt": job.attempts})

    def _terminal_failure(
        self,
        session: Session,
        job: ProcessingJob,
        step: JobStep,
        now: datetime,
        code: str,
        *,
        invalidate_video: bool = True,
    ) -> None:
        job.status = "FAILED"
        job.error_code = code
        job.error_message = failure_message(job, code)
        job.updated_at = now
        step.status = "FAILED"
        step.lease_token = step.lease_expires_at = None
        video = session.get(Video, job.video_id)
        if (
            invalidate_video
            and code not in OPERATIONAL_MEDIA_ERRORS
            and video is not None
            and video.status == "QUARANTINED"
        ):
            video.status = "FAILED"
            video.error_code = code
        self._event(session, job, "FAILED", {"error_code": code})

    def fail(
        self,
        job_id,
        token,
        error_code: str,
        error_message: str | None = None,
        retryable: bool = False,
        invalidate_video: bool = True,
    ) -> bool:
        if not re.fullmatch(r"[A-Z0-9_]{1,80}", error_code):
            error_code = "PROCESSING_FAILED"
        now = utcnow()
        with self.session_factory.begin() as session:
            state = self._fenced(session, job_id, token, now)
            if state is None:
                return False
            job, step = state
            # Never persist raw exception text, paths, or broker messages.
            job.error_code = error_code
            job.error_message = failure_message(job, error_code)
            if retryable and job.attempts < self.settings.max_job_attempts:
                self._retry(session, job, step, now)
            else:
                self._terminal_failure(
                    session, job, step, now, error_code, invalidate_video=invalidate_video
                )
            return True

    def reconcile_expired(self, limit: int = 100) -> int:
        now = utcnow()
        recovered = 0
        with self.session_factory.begin() as session:
            query = (
                select(ProcessingJob)
                .join(JobStep, JobStep.job_id == ProcessingJob.id)
                .where(
                    JobStep.stage == PROCESSING_STAGE,
                    JobStep.status == "RUNNING",
                    JobStep.lease_expires_at <= now,
                    ProcessingJob.status.not_in(("COMPLETED", "FAILED")),
                )
                .order_by(JobStep.lease_expires_at)
                .limit(limit)
                .with_for_update(skip_locked=True, of=ProcessingJob)
            )
            for job in session.scalars(query):
                result = session.execute(
                    update(JobStep)
                    .where(
                        JobStep.job_id == job.id,
                        JobStep.stage == PROCESSING_STAGE,
                        JobStep.status == "RUNNING",
                        JobStep.lease_expires_at <= now,
                    )
                    .values(status="PENDING", lease_token=None, lease_expires_at=None)
                )
                if result.rowcount != 1:
                    continue
                step = session.scalar(
                    select(JobStep).where(
                        JobStep.job_id == job.id, JobStep.stage == PROCESSING_STAGE
                    )
                )
                job.error_code = "LEASE_EXPIRED"
                job.error_message = PUBLIC_FAILURE_MESSAGE
                if job.attempts < self.settings.max_job_attempts:
                    self._retry(session, job, step, now)
                else:
                    self._terminal_failure(session, job, step, now, "ATTEMPTS_EXHAUSTED")
                recovered += 1
        if recovered < limit:
            recovered += self.reconcile_pending_delivery(limit=limit - recovered)
        return recovered

    def reconcile_pending_delivery(self, limit: int = 100) -> int:
        """Recover broker-accepted commands that never acquired a worker lease.

        `_dispatch_recoveries` counts accepted-message recovery cycles, independently
        of worker attempts and outbox publish attempts (including broker failures).
        Rearming the same outbox retains its unique command/idempotency key. This
        is bounded at max_job_attempts recoveries per job, not exactly-once delivery.
        """
        if limit <= 0:
            return 0
        now = utcnow()
        timeout = getattr(self.settings, "broker_visibility_timeout_seconds", None)
        if timeout is None:
            timeout = getattr(self.settings, "broker_visibility_timeout", 900)
        cutoff = now - timedelta(seconds=max(1, int(timeout)))
        latest_event_id = (
            select(OutboxEvent.id)
            .where(OutboxEvent.job_id == ProcessingJob.id)
            .order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
            .limit(1)
            .correlate(ProcessingJob)
            .scalar_subquery()
        )
        recovered = 0
        with self.session_factory.begin() as session:
            query = (
                select(ProcessingJob)
                .join(JobStep, JobStep.job_id == ProcessingJob.id)
                .join(OutboxEvent, OutboxEvent.id == latest_event_id)
                .where(
                    ProcessingJob.status == "PENDING",
                    JobStep.stage == PROCESSING_STAGE,
                    JobStep.status == "PENDING",
                    JobStep.lease_token.is_(None),
                    OutboxEvent.status == "PUBLISHED",
                    OutboxEvent.published_at <= cutoff,
                )
                .order_by(OutboxEvent.published_at, ProcessingJob.id)
                .limit(limit)
                .with_for_update(skip_locked=True, of=ProcessingJob)
            )
            for job in session.scalars(query):
                # Claim/complete/recovery consistently lock job before step. The
                # conditional write also serializes the SQLite test fallback.
                fenced = session.execute(
                    update(JobStep)
                    .where(
                        JobStep.job_id == job.id,
                        JobStep.stage == PROCESSING_STAGE,
                        JobStep.status == "PENDING",
                        JobStep.lease_token.is_(None),
                    )
                    .values(heartbeat_at=JobStep.heartbeat_at)
                )
                if fenced.rowcount != 1:
                    continue
                step = session.scalar(
                    select(JobStep).where(
                        JobStep.job_id == job.id,
                        JobStep.stage == PROCESSING_STAGE,
                    )
                )
                event = session.scalar(
                    select(OutboxEvent)
                    .where(
                        OutboxEvent.job_id == job.id,
                        OutboxEvent.idempotency_key == f"job:{job.id}:attempt:{job.attempts + 1}",
                        OutboxEvent.status == "PUBLISHED",
                        OutboxEvent.published_at <= cutoff,
                    )
                    .with_for_update(skip_locked=True)
                )
                if event is None:
                    continue
                count = step.checkpoint.get("_dispatch_recoveries", 0)
                budget = self.settings.max_job_attempts
                if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                    count = budget  # Invalid internal counter must not enable unlimited retries.
                if count >= budget:
                    self._terminal_failure(
                        session, job, step, now, "BROKER_DELIVERY_EXHAUSTED", invalidate_video=False
                    )
                    recovered += 1
                    continue
                result = session.execute(
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.id == event.id,
                        OutboxEvent.status == "PUBLISHED",
                        OutboxEvent.published_at == event.published_at,
                        OutboxEvent.published_at <= cutoff,
                        OutboxEvent.claim_token.is_(None),
                    )
                    .values(
                        status="PENDING",
                        published_at=None,
                        claim_token=None,
                        lease_expires_at=None,
                        next_attempt_at=now,
                        last_error_code="BROKER_DELIVERY_DELAY",
                    )
                )
                if result.rowcount != 1:
                    continue
                step.checkpoint = {**step.checkpoint, "_dispatch_recoveries": count + 1}
                job.updated_at = now
                job.error_code = "BROKER_DELIVERY_DELAY"
                job.error_message = PUBLIC_FAILURE_MESSAGE
                self._event(session, job, "DELIVERY_RECOVERY_SCHEDULED", {"recovery": count + 1})
                recovered += 1
        return recovered
