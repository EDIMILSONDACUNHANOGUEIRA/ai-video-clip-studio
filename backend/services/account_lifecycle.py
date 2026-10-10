"""The person's own data (LGPD, docs/ACCOUNTS.md): export it, or delete the account.

Export returns, in one JSON document, everything the service keeps about the account: the account
itself, its plan and usage, and per project the settings, videos, transcripts, clips with every
revision, music and jobs. The media files are downloaded from the Studio; the export lists them.

Deletion happens in two steps. The request disables the account immediately (every session ends and
nothing new can be queued) and asks the account's running jobs to stop. Then ``AccountPurger``, run
by the API's background loop, deletes each project through the regular deletion service (which
verifies every file and waits for the workers to confirm the cancellations) and finally anonymizes
the account row. Usage records stay, without anything personal, for the accounting the law requires.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, select, update

from backend.core.errors import DomainError
from backend.models import (
    AccountActivity,
    AccountToken,
    BillingAccount,
    BillingEvent,
    Clip,
    ClipRevision,
    DeletionOperation,
    MarketingPreference,
    MusicAsset,
    ProcessingJob,
    Project,
    ReengagementOffer,
    SubscriptionHistory,
    Transcript,
    TranscriptSegment,
    UsageRecord,
    User,
    UserQuota,
    Video,
    utcnow,
)

TERMS_VERSION = "2026-10-08"
EXPORT_FORMAT = "clipstudio-account-export-v1"
log = logging.getLogger("studio.events")


def _iso(value):
    return value.isoformat() if value is not None else None


def export_account(session, settings, owner: UUID) -> dict:
    from backend.services import quotas

    user = session.get(User, owner)
    projects = []
    for project in session.scalars(select(Project).where(Project.user_id == owner).order_by(Project.created_at)):
        videos = list(session.scalars(select(Video).where(Video.project_id == project.id)))
        video_ids = [video.id for video in videos]
        transcripts = []
        for transcript in session.scalars(select(Transcript).where(Transcript.video_id.in_(video_ids))):
            segments = session.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript.id)
                                       .order_by(TranscriptSegment.ordinal))
            transcripts.append({"video_id": str(transcript.video_id), "language": transcript.language,
                                "segments": [{"start_us": s.start_us, "end_us": s.end_us, "text": s.text} for s in segments]})
        clips = []
        for clip in session.scalars(select(Clip).where(Clip.project_id == project.id).order_by(Clip.created_at)):
            revisions = session.scalars(select(ClipRevision).where(ClipRevision.clip_id == clip.id).order_by(ClipRevision.revision))
            clips.append({"id": str(clip.id), "video_id": str(clip.video_id), "created_at": _iso(clip.created_at),
                          "revisions": [{"revision": r.revision, "created_at": _iso(r.created_at), "document": r.document}
                                        for r in revisions]})
        jobs = session.scalars(select(ProcessingJob).where(ProcessingJob.project_id == project.id).order_by(ProcessingJob.created_at))
        music = session.scalars(select(MusicAsset).where(MusicAsset.project_id == project.id))
        projects.append({
            "id": str(project.id), "title": project.title, "platform": project.platform, "style": project.style,
            "duration_preset": project.duration_preset, "created_at": _iso(project.created_at),
            "settings": {key: value for key, value in project.config.items() if key != "deletion_pending"},
            "videos": [{"id": str(v.id), "original_name": v.original_name, "bytes": v.bytes, "mime_type": v.mime_type,
                        "duration_us": v.duration_us, "status": v.status} for v in videos],
            "transcripts": transcripts, "clips": clips,
            "music": [{"id": str(m.id), "original_name": m.original_name, "bytes": m.bytes, "status": m.status,
                       "created_at": _iso(m.created_at)} for m in music],
            "jobs": [{"id": str(j.id), "pipeline": (j.configuration or {}).get("pipeline", "media_preparation"),
                      "status": j.status, "created_at": _iso(j.created_at)} for j in jobs],
        })
    usage = session.scalars(select(UsageRecord).where(UsageRecord.user_id == owner).order_by(UsageRecord.recorded_at))
    preference = session.get(MarketingPreference, owner)
    activity = session.get(AccountActivity, owner)
    billing = session.get(BillingAccount, owner)
    offers = session.scalars(select(ReengagementOffer).where(ReengagementOffer.user_id == owner)
                            .order_by(ReengagementOffer.created_at))
    subscriptions = session.scalars(select(SubscriptionHistory).where(SubscriptionHistory.user_id == owner))
    return {
        "format": EXPORT_FORMAT, "generated_at": _iso(utcnow()),
        "account": {"id": str(user.id), "email": user.email, "role": user.role, "created_at": _iso(user.created_at),
                    "email_verified_at": _iso(user.email_verified_at), "terms_version": user.terms_version,
                    "terms_accepted_at": _iso(user.terms_accepted_at)},
        "plan": quotas.summary(session, settings, owner),
        "usage": [{"kind": u.kind, "amount": u.amount, "unit": u.unit, "recorded_at": _iso(u.recorded_at),
                   "project_id": str(u.project_id) if u.project_id else None} for u in usage],
        "projects": projects,
        "marketing": {"email_consent": preference.email_consent if preference else False,
                      "analytics_consent": preference.analytics_consent if preference else False,
                      "consented_at": _iso(preference.consented_at) if preference else None,
                      "unsubscribed_at": _iso(preference.unsubscribed_at) if preference else None,
                      "offers": [{"id": str(o.id), "campaign_id": str(o.campaign_id), "status": o.status,
                                  "expires_at": _iso(o.expires_at), "queued_at": _iso(o.queued_at),
                                  "opened_at": _iso(o.opened_at), "clicked_at": _iso(o.clicked_at),
                                  "converted_at": _iso(o.converted_at)} for o in offers]},
        "last_seen_at": _iso(activity.last_seen_at) if activity else None,
        "billing": {"plan": billing.plan_id, "status": billing.status,
                    "period_start": _iso(billing.current_period_start),
                    "period_end": _iso(billing.current_period_end),
                    "cancel_at_period_end": billing.cancel_at_period_end} if billing else None,
        "subscription_history": [{"status": s.status, "started_at": _iso(s.started_at),
                                  "ended_at": _iso(s.ended_at)} for s in subscriptions],
        "notes": ["Os arquivos de vídeo e os cortes renderizados são baixados pelo Studio enquanto existirem.",
                  "Senhas não são exportadas: guardamos apenas um resumo criptográfico que não permite recuperá-las."],
    }


def request_deletion(session, user: User, jobs) -> list[UUID]:
    """Disables the account now; returns the jobs asked to stop. The purge finishes the work."""
    user.disabled = True
    user.deletion_requested_at = user.deletion_requested_at or utcnow()
    user.session_epoch += 1
    active = list(session.scalars(select(ProcessingJob.id).where(
        ProcessingJob.owner_id == user.id, ProcessingJob.status.not_in(("COMPLETED", "FAILED")))))
    return active


class AccountPurger:
    """Deletes the projects of accounts whose deletion was requested, then anonymizes them."""

    def __init__(self, sessions, storage, jobs, settings, *, interval_seconds: float = 60, clock=time.monotonic):
        from backend.services.deletion import DeletionService

        self.sessions, self.jobs, self.settings = sessions, jobs, settings
        self.deletion = DeletionService(sessions, storage, jobs)
        self.interval, self.clock, self._last = interval_seconds, clock, None

    def tick(self, *, force: bool = False) -> int:
        """Runs at most once per interval from the API loop; returns how many accounts were finished."""
        now = self.clock()
        if not force and self._last is not None and now - self._last < self.interval:
            return 0
        self._last = now
        with self.sessions() as session:
            pending = list(session.scalars(select(User.id).where(
                User.deletion_requested_at.is_not(None), User.email.is_not(None)).limit(5)))
        return sum(self.purge(user_id) for user_id in pending)

    def _release_abandoned_uploads(self, user_id: UUID, requested_at) -> None:
        """A direct upload URL can still be used until it expires; after that (and a margin) an
        unfinished upload of a deleted account will never finish."""
        if utcnow() < requested_at + timedelta(seconds=self.settings.storage_url_ttl_seconds + 60):
            return
        with self.sessions.begin() as session:
            project_ids = select(Project.id).where(Project.user_id == user_id)
            for video in session.scalars(select(Video).where(Video.project_id.in_(project_ids), Video.status == "QUARANTINED")):
                if not video.media_metadata.get("upload_complete"):
                    video.status, video.error_code = "FAILED", "ACCOUNT_DELETED"
            if utcnow() >= requested_at + timedelta(minutes=10):
                for asset in session.scalars(select(MusicAsset).where(MusicAsset.project_id.in_(project_ids),
                                                                       MusicAsset.status == "QUARANTINED")):
                    asset.status, asset.error_code = "FAILED", "ACCOUNT_DELETED"

    def purge(self, user_id: UUID) -> bool:
        with self.sessions() as session:
            user = session.get(User, user_id)
            if user is None or user.deletion_requested_at is None or user.email is None:
                return False
            requested_at = user.deletion_requested_at
            projects = list(session.scalars(select(Project.id).where(Project.user_id == user_id)))
        self._release_abandoned_uploads(user_id, requested_at)
        for project_id in projects:
            try:
                view = self.deletion.preview(user_id, project_id, "project")
                if view["active_jobs"]:
                    self.deletion.cancel_jobs(user_id, UUID(view["id"]))
                    continue  # the workers confirm the cancellation; the next round deletes
                if view["uploads_in_progress"]:
                    continue
                self.deletion.execute(user_id, UUID(view["id"]))
            except DomainError as refused:
                log.warning("account purge postponed %s", refused.code, extra={"status": "retry"})
        with self.sessions.begin() as session:
            if session.scalar(select(Project.id).where(Project.user_id == user_id).limit(1)) is not None:
                return False
            user = session.get(User, user_id, with_for_update=True)
            session.execute(delete(DeletionOperation).where(DeletionOperation.owner_id == user_id))
            session.execute(delete(AccountToken).where(AccountToken.user_id == user_id))
            session.execute(delete(UserQuota).where(UserQuota.user_id == user_id))
            # The account explicitly requested its removal. Stop marketing and sever provider mappings;
            # anonymous usage/financial deltas and the opaque subscription cohort remain for accounting.
            session.execute(delete(ReengagementOffer).where(ReengagementOffer.user_id == user_id))
            session.execute(delete(MarketingPreference).where(MarketingPreference.user_id == user_id))
            session.execute(delete(AccountActivity).where(AccountActivity.user_id == user_id))
            session.execute(delete(BillingAccount).where(BillingAccount.user_id == user_id))
            session.execute(update(BillingEvent).where(BillingEvent.owner_id == user_id).values(owner_id=None))
            user.email = user.password_hash = user.email_verified_at = None
            user.terms_version = user.terms_accepted_at = None
            user.local_code, user.role, user.disabled = f"deleted:{user_id}", "user", True
        log.info("account deleted", extra={"status": "completed"})
        return True


def require_deletion_confirmation(user: User, password: str, confirmation: str) -> None:
    from backend.services.accounts import WRONG_PASSWORD, password_matches

    if confirmation != "EXCLUIR":
        raise DomainError("CONFIRMATION_REQUIRED", "Digite EXCLUIR para confirmar.", 422)
    if not password_matches(user, password):
        raise DomainError(*WRONG_PASSWORD)
