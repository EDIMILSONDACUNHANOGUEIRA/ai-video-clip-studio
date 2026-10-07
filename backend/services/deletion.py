"""Server-generated previews; write fencing, shared references and durable retries."""

import hashlib
import json
import stat
import time
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, select

from backend.core.errors import DomainError
from backend.models import (
    Clip,
    ClipCandidate,
    ClipRevision,
    DeletionOperation,
    JobEvent,
    JobStep,
    MediaArtifact,
    MusicAsset,
    OutboxEvent,
    ProcessingJob,
    Project,
    RenderJob,
    Scene,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
    Video,
    utcnow,
)
from backend.services.caches import cache_files
from backend.services.storage_categories import category, summarize
from storage.inventory import is_link

BRAND_KIT_MESSAGE = (
    "O kit de marca usa uma imagem ou vinheta guardada com este vídeo. "
    "Troque-a no kit de marca antes de excluir o vídeo."
)


def reject(code, message="A exclusão foi interrompida. Atualize a prévia e tente novamente."):
    raise DomainError(code, message, 409)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class DeletionService:
    def __init__(self, sessions, storage, jobs):
        self.sessions, self.storage, self.jobs = sessions, storage, jobs

    def _project(self, session, owner, target, scope):
        if scope not in {"project", "video"}:
            reject("DELETION_SCOPE_INVALID")
        project_id = target
        if scope == "video":
            video = session.get(Video, target)
            project_id = video.project_id if video else None
        project = session.scalar(
            select(Project)
            .where(Project.id == project_id, Project.user_id == owner)
            .with_for_update()
        )
        if not project:
            raise DomainError("NOT_FOUND", "Projeto ou vídeo não encontrado.", 404)
        return project

    def _graph(self, session, project_id, target, scope):
        videos = list(
            session.scalars(
                select(Video).where(
                    Video.project_id == project_id,
                    True if scope == "project" else Video.id == target,
                )
            )
        )
        ids = [v.id for v in videos]
        jobs = list(
            session.scalars(
                select(ProcessingJob).where(
                    ProcessingJob.project_id == project_id,
                    True if scope == "project" else ProcessingJob.video_id.in_(ids),
                )
            )
        )
        job_ids = [j.id for j in jobs]
        artifacts = list(
            session.scalars(
                select(MediaArtifact).where(
                    MediaArtifact.project_id == project_id,
                    True if scope == "project" else MediaArtifact.job_id.in_(job_ids),
                )
            )
        )
        music = (
            list(session.scalars(select(MusicAsset).where(MusicAsset.project_id == project_id)))
            if scope == "project"
            else []
        )
        clips = list(
            session.scalars(
                select(Clip).where(
                    Clip.project_id == project_id,
                    True if scope == "project" else Clip.video_id.in_(ids),
                )
            )
        )
        steps = list(session.scalars(select(JobStep).where(JobStep.job_id.in_(job_ids))))
        clip_ids = [c.id for c in clips]
        revisions = list(
            session.scalars(select(ClipRevision).where(ClipRevision.clip_id.in_(clip_ids)))
        )
        active = [
            j
            for j in jobs
            if j.status not in {"COMPLETED", "FAILED"}
            or j.auto_edit_status in {"waiting_generation", "queued", "editing"}
            or j.configuration.get("cancel_requested")
            and not j.configuration.get("cancel_acknowledged")
        ]
        active_ids = {j.id for j in active}
        for job in jobs:
            if job.id not in active_ids and any(
                s.job_id == job.id and s.active_tokens for s in steps
            ):
                active.append(job)
        uploads = [
            v
            for v in videos
            if v.status == "QUARANTINED"
            and not v.media_metadata.get("upload_complete")
            and not any(j.video_id == v.id for j in jobs)
        ]
        uploads += [m for m in music if m.status == "QUARANTINED"]
        return dict(
            project_id=project_id,
            scope=scope,
            videos=videos,
            jobs=jobs,
            artifacts=artifacts,
            music=music,
            clips=clips,
            steps=steps,
            revisions=revisions,
            active=active,
            uploads=uploads,
        )

    def _outside_refs(self, session, graph):
        refs = set()
        # A video deletion keeps its own project, so the project's brand kit counts too.
        configs = select(Project.config)
        if graph.get("scope") != "video":
            configs = configs.where(Project.id != graph["project_id"])
        for value in session.scalars(configs):
            refs.update(strings({k: v for k, v in value.items() if k != "deletion_pending"}))
        for _model, column, exclude_column, ids in (
            (
                ProcessingJob,
                ProcessingJob.configuration,
                ProcessingJob.id,
                [j.id for j in graph["jobs"]],
            ),
            (
                ClipRevision,
                ClipRevision.document,
                ClipRevision.id,
                [r.id for r in graph["revisions"]],
            ),
            (
                MediaArtifact,
                MediaArtifact.metadata_json,
                MediaArtifact.id,
                [a.id for a in graph["artifacts"]],
            ),
            (JobStep, JobStep.checkpoint, JobStep.id, [s.id for s in graph["steps"]]),
        ):
            for value in session.scalars(select(column).where(exclude_column.not_in(ids))):
                refs.update(strings(value))
        for model, items in (
            (Video, graph["videos"]),
            (MusicAsset, graph["music"]),
            (MediaArtifact, graph["artifacts"]),
        ):
            refs.update(
                session.scalars(
                    select(model.storage_key).where(model.id.not_in([r.id for r in items]))
                )
            )
        for column, predicate in (
            (
                RenderJob.processing_job_id,
                RenderJob.clip_revision_id.not_in([r.id for r in graph["revisions"]]),
            ),
            (
                RenderJob.clip_revision_id,
                RenderJob.processing_job_id.not_in([j.id for j in graph["jobs"]]),
            ),
            (
                RenderJob.artifact_id,
                RenderJob.clip_revision_id.not_in([r.id for r in graph["revisions"]]),
            ),
            (ProcessingJob.video_id, ProcessingJob.id.not_in([r.id for r in graph["jobs"]])),
            (Clip.video_id, Clip.id.not_in([r.id for r in graph["clips"]])),
            (Clip.job_id, Clip.id.not_in([r.id for r in graph["clips"]])),
        ):
            refs.update(
                str(value)
                for value in session.scalars(select(column).where(predicate))
                if value is not None
            )
        return refs

    def _remote_entry(self, key, kind, group, row=None):
        """Manifest entry for an object-storage key: size + ETag/mtime instead of an inode."""
        size = self.storage.size(key)
        if size is None:
            return dict(key=key, missing=True, bytes=0, kind=kind, category=group, remote=True)
        fingerprint = self.storage.fingerprint(key) or {}
        return dict(
            key=key, bytes=size, remote=True, etag=fingerprint.get("etag"),
            modified=fingerprint.get("modified"),
            sha256=row.checksum
            if row is not None and row.bytes == size and row.checksum != "0" * 64
            else None,
            kind=kind, category=group,
        )

    def _verify_remote(self, f, deadline, *, verify_hash=True):
        size = self.storage.size(f["key"])
        if size is None:
            return False  # Authorized retry after an interrupted deletion.
        if f.get("missing") or size != f["bytes"] or self.storage.fingerprint(f["key"]) != {
            "etag": f.get("etag"), "modified": f.get("modified")
        }:
            reject("DELETION_FILE_CHANGED")
        if verify_hash and f.get("sha256"):
            recorded = getattr(self.storage, "checksum_metadata", lambda _key: None)(f["key"])
            if recorded is None:
                digest = hashlib.sha256()
                with self.storage.open(f["key"]) as stream:
                    while block := stream.read(1024 * 1024):
                        if time.monotonic() > deadline:
                            reject("DELETION_BUDGET_EXCEEDED")
                        digest.update(block)
                recorded = digest.hexdigest()
            if recorded != f["sha256"]:
                reject("DELETION_FILE_CHANGED")
        return True

    def _snapshot(self, session, project, target, scope):
        graph = self._graph(session, project.id, target, scope)
        if scope == "video":
            kit = set(strings(project.config.get("brand_kit") or {}))
            if any(str(a.id) in kit for a in graph["artifacts"]):
                reject("DELETION_BRAND_KIT_REFERENCE", BRAND_KIT_MESSAGE)
        outside = self._outside_refs(session, graph)
        selected = [*graph["videos"], *graph["artifacts"], *graph["music"]]
        if any(str(row.id) in outside for row in [*selected, *graph["jobs"], *graph["revisions"]]):
            reject(
                "DELETION_SHARED_REFERENCE",
                "Há referências compartilhadas a este projeto. Preserve ou desvincule esses recursos antes de excluir.",
            )
        files, shared = [], 0
        for row in selected:
            if row.storage_key in outside:
                shared += 1
                continue
            kind = (
                "source"
                if isinstance(row, Video)
                else "music"
                if isinstance(row, MusicAsset)
                else row.kind
            )
            group = category(kind, getattr(row, "mime_type", None))
            if self.storage.is_remote(row.storage_key):
                files.append(self._remote_entry(row.storage_key, kind, group, row))
                continue
            path = self.storage.resolve(row.storage_key)
            if not path.exists():
                files.append(dict(key=row.storage_key, missing=True, bytes=0, kind=kind,
                                  category=group))
                continue
            info = path.lstat()
            if is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                reject("DELETION_UNSAFE_PATH")
            files.append(
                dict(
                    key=row.storage_key,
                    bytes=info.st_size,
                    mtime=info.st_mtime_ns,
                    inode=info.st_ino,
                    device=info.st_dev,
                    sha256=row.checksum
                    if row.bytes == info.st_size and row.checksum != "0" * 64
                    else None,
                    kind=kind,
                    category=group,
                )
            )
        # Delete only attempt files whose ownership was recorded by a worker lease.
        workspaces = set()
        scan_deadline, scanned_directories = time.monotonic() + 10, 0
        for step in graph["steps"]:
            workspaces.update(step.workspace_keys or [])
        for key in sorted(workspaces):
            import re

            if not isinstance(key, str) or not re.fullmatch(
                r"attempts/[a-f0-9]{32}/workspace|artifacts/[a-f0-9]{32}\.[a-z0-9]{1,8}|a/[a-f0-9]{32}/asset-[a-z0-9.-]{1,64}|sources/[a-f0-9]{32}/[a-f0-9]{32}\.mp4",
                key,
            ):
                reject("DELETION_UNSAFE_PATH")
            if self.storage.is_remote(key):
                # Objects a worker uploaded for this attempt (attempt workspaces stay local).
                if key in outside or any(f["key"] == key for f in files):
                    continue
                entry = self._remote_entry(key, "temporary", category("temporary"))
                if not entry.get("missing"):
                    files.append(entry)
                continue
            root = self.storage.resolve(key)
            if not root.exists():
                continue
            if root.is_file():
                if any(f["key"] == key for f in files):
                    continue
                if key in outside:
                    continue
                info = root.lstat()
                if is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    reject("DELETION_UNSAFE_PATH")
                files.append(
                    dict(
                        key=key,
                        bytes=info.st_size,
                        mtime=info.st_mtime_ns,
                        inode=info.st_ino,
                        device=info.st_dev,
                        sha256=None,
                        kind="temporary",
                    )
                )
                continue
            import os

            for directory, children, names in os.walk(root, followlinks=False):
                scanned_directories += 1
                if scanned_directories > 20000 or time.monotonic() > scan_deadline:
                    reject("DELETION_SCAN_LIMIT")
                from pathlib import Path

                base = Path(directory)
                for child in children:
                    self.storage.resolve((base / child).relative_to(self.storage.root).as_posix())
                for name in names:
                    relative = (base / name).relative_to(self.storage.root).as_posix()
                    if relative in outside or any(
                        relative.startswith(ref.rstrip("/") + "/")
                        for ref in outside
                        if ref.startswith("attempts/")
                    ):
                        continue
                    path = self.storage.resolve(relative)
                    info = path.lstat()
                    if is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        reject("DELETION_UNSAFE_PATH")
                    files.append(
                        dict(
                            key=relative,
                            bytes=info.st_size,
                            mtime=info.st_mtime_ns,
                            inode=info.st_ino,
                            device=info.st_dev,
                            sha256=None,
                            kind="temporary",
                        )
                    )
                    if len(files) > 20000:
                        reject("DELETION_SCAN_LIMIT")
        # Regenerable semantic embeddings of a deleted project go with it; a scan
        # that cannot finish removes none of them (cleanup can do it later).
        cache_complete = True
        if scope == "project":
            cached, cache_complete = cache_files(self.storage, {str(project.id)})
            if cache_complete:
                files.extend({k: v for k, v in f.items() if k != "project_id"} for f in cached)
        files = sorted({f["key"]: f for f in files}.values(), key=lambda f: f["key"])
        record_ids = {
            name: sorted(str(r.id) for r in graph[name])
            for name in ("videos", "jobs", "artifacts", "music", "clips", "revisions")
        }
        return graph, dict(
            files=files,
            record_ids=record_ids,
            shared_files_preserved=shared,
            counts={k: len(graph[k]) for k in ("videos", "clips", "artifacts", "music")},
            bytes=sum(f["bytes"] for f in files),
            active_jobs=[str(j.id) for j in graph["active"]],
            uploads_in_progress=len(graph["uploads"]),
            semantic_cache_skipped=not cache_complete,
        )

    def view(self, operation):
        m = operation.manifest
        return dict(
            id=str(operation.id),
            scope=operation.scope,
            target_id=str(operation.target_id),
            project_id=str(operation.project_id),
            status=operation.status,
            files=sum(not f.get("missing") for f in m["files"]),
            bytes=m["bytes"],
            counts=m["counts"],
            categories={
                kind: sum(f["bytes"] for f in m["files"] if f["kind"] == kind)
                for kind in sorted({f["kind"] for f in m["files"]})
            },
            friendly_categories=self._friendly(m["files"]),
            semantic_cache_skipped=m.get("semantic_cache_skipped", False),
            shared_files_preserved=m["shared_files_preserved"],
            active_jobs=len(m.get("active_jobs", [])),
            uploads_in_progress=m.get("uploads_in_progress", 0),
            expires_at=(operation.created_at + timedelta(minutes=15)).isoformat(),
            limitations=[
                "Temporários anteriores ao registro de ownership permanecem protegidos.",
                "A licença e os direitos dos recursos são declarações do usuário.",
            ],
        )

    @staticmethod
    def _friendly(files):
        totals = {}
        for f in files:
            group = f.get("category") or category(f["kind"])
            totals[group] = totals.get(group, 0) + f["bytes"]
        return summarize(totals)

    def preview(self, owner, target, scope):
        with self.sessions.begin() as session:
            project = self._project(session, owner, target, scope)
            pending = session.scalar(
                select(DeletionOperation).where(
                    DeletionOperation.project_id == project.id,
                    DeletionOperation.owner_id == owner,
                    DeletionOperation.status == "RUNNING",
                )
            )
            if pending:
                if pending.scope == scope and pending.target_id == target:
                    return self.view(pending)
                reject("DELETION_PENDING")
            _, manifest = self._snapshot(session, project, target, scope)
            op = DeletionOperation(
                id=uuid4(),
                owner_id=owner,
                project_id=project.id,
                target_id=target,
                scope=scope,
                manifest=manifest,
                status="PREVIEW",
            )
            session.add(op)
            session.flush()
            return self.view(op)

    def _operation(self, session, owner, identifier):
        op = session.scalar(
            select(DeletionOperation)
            .where(DeletionOperation.id == identifier, DeletionOperation.owner_id == owner)
            .with_for_update()
        )
        if not op:
            raise DomainError("NOT_FOUND", "Prévia não encontrada.", 404)
        return op

    def cancel_jobs(self, owner, identifier):
        with self.sessions.begin() as session:
            op = self._operation(session, owner, identifier)
            project = self._project(session, owner, op.target_id, op.scope)
            graph = self._graph(session, project.id, op.target_id, op.scope)
            identifiers = [j.id for j in graph["active"]]
        for identifier in identifiers:
            self.jobs.request_cancel(identifier, owner)
        return {"requested": len(identifiers), "requires_new_preview": True}

    def execute(self, owner, identifier):
        with self.sessions.begin() as session:
            op = self._operation(session, owner, identifier)
            if op.status == "DONE":
                return self.view(op)
            project = self._project(session, owner, op.target_id, op.scope)
            if op.status == "PREVIEW":
                if utcnow() > op.created_at + timedelta(minutes=15):
                    reject("DELETION_PREVIEW_EXPIRED")
                graph, current = self._snapshot(session, project, op.target_id, op.scope)
                if graph["active"] or graph["uploads"]:
                    reject(
                        "DELETION_BUSY",
                        "Cancele os jobs, aguarde a confirmação dos workers e gere uma nova prévia.",
                    )
                if fingerprint(current) != fingerprint(op.manifest):
                    reject("DELETION_PREVIEW_CHANGED")
                if project.config.get("deletion_pending") not in {None, str(op.id)}:
                    reject("DELETION_PENDING")
                project.config = {**project.config, "deletion_pending": str(op.id)}
                op.status = "RUNNING"
        # Durable authorization is committed before the first filesystem change.
        with self.sessions.begin() as session:
            op = self._operation(session, owner, identifier)
            project = self._project(session, owner, op.target_id, op.scope)
            if op.status != "RUNNING" or project.config.get("deletion_pending") != str(op.id):
                reject("DELETION_STATE_INVALID")
            graph = self._graph(session, project.id, op.target_id, op.scope)
            if graph["active"] or graph["uploads"]:
                reject("DELETION_BUSY")
            if op.manifest["record_ids"] != {
                name: sorted(str(row.id) for row in graph[name])
                for name in ("videos", "jobs", "artifacts", "music", "clips", "revisions")
            }:
                reject("DELETION_PREVIEW_CHANGED")
            outside = self._outside_refs(session, graph)
            deadline = time.monotonic() + 120
            for f in op.manifest["files"]:
                if f["key"] in outside:
                    reject("DELETION_SHARED_REFERENCE")
                if f.get("remote"):
                    self._verify_remote(f, deadline)
                    continue
                path = self.storage.resolve(f["key"])
                if not path.exists():
                    continue  # Authorized retry after an interrupted deletion.
                info = path.lstat()
                if (
                    f.get("missing")
                    or is_link(info)
                    or info.st_nlink != 1
                    or not stat.S_ISREG(info.st_mode)
                    or (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)
                    != (f["bytes"], f["mtime"], f["inode"], f["device"])
                ):
                    reject("DELETION_FILE_CHANGED")
                if f.get("sha256"):
                    digest = hashlib.sha256()
                    with path.open("rb") as stream:
                        while block := stream.read(1024 * 1024):
                            if time.monotonic() > deadline:
                                reject("DELETION_BUDGET_EXCEEDED")
                            digest.update(block)
                    if digest.hexdigest() != f["sha256"]:
                        reject("DELETION_FILE_CHANGED")
            # Re-check resolved absolute paths immediately before each individual unlink.
            for f in op.manifest["files"]:
                if f.get("remote"):
                    if self._verify_remote(f, deadline, verify_hash=False):
                        self.storage.delete(f["key"])
                    continue
                path = self.storage.resolve(f["key"])
                if path.exists():
                    info = path.lstat()
                    if (
                        is_link(info)
                        or info.st_nlink != 1
                        or (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)
                        != (f["bytes"], f["mtime"], f["inode"], f["device"])
                    ):
                        reject("DELETION_FILE_CHANGED")
                    path.unlink()
            job_ids = [j.id for j in graph["jobs"]]
            clip_ids = [c.id for c in graph["clips"]]
            video_ids = [v.id for v in graph["videos"]]
            transcript_ids = list(
                session.scalars(select(Transcript.id).where(Transcript.video_id.in_(video_ids)))
            )
            segment_ids = list(
                session.scalars(
                    select(TranscriptSegment.id).where(
                        TranscriptSegment.transcript_id.in_(transcript_ids)
                    )
                )
            )
            revision_ids = [r.id for r in graph["revisions"]]
            for model, predicate in (
                (RenderJob, RenderJob.clip_revision_id.in_(revision_ids)),
                (ClipRevision, ClipRevision.id.in_(revision_ids)),
                (Clip, Clip.id.in_(clip_ids)),
                (ClipCandidate, ClipCandidate.video_id.in_(video_ids)),
                (Scene, Scene.video_id.in_(video_ids)),
                (TranscriptWord, TranscriptWord.segment_id.in_(segment_ids)),
                (TranscriptSegment, TranscriptSegment.id.in_(segment_ids)),
                (Transcript, Transcript.id.in_(transcript_ids)),
                (MediaArtifact, MediaArtifact.id.in_([a.id for a in graph["artifacts"]])),
                (JobEvent, JobEvent.job_id.in_(job_ids)),
                (OutboxEvent, OutboxEvent.job_id.in_(job_ids)),
                (JobStep, JobStep.job_id.in_(job_ids)),
                (ProcessingJob, ProcessingJob.id.in_(job_ids)),
                (Video, Video.id.in_(video_ids)),
            ):
                session.execute(delete(model).where(predicate))
            if op.scope == "project":
                session.execute(delete(MusicAsset).where(MusicAsset.project_id == project.id))
                session.delete(project)
            else:
                project.config = {
                    k: v for k, v in project.config.items() if k != "deletion_pending"
                }
            op.status = "DONE"
            return self.view(op)
