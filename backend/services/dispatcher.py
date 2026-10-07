"""Transactional outbox with expiring claims and publication outside DB locks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update

from backend.models import OutboxEvent, utcnow
from backend.services.jobs import JobService


@dataclass(frozen=True)
class OutboxClaim:
    event_id: UUID
    job_id: UUID
    token: UUID
    attempt: int


class Dispatcher:
    def __init__(self, session_factory, settings, publisher) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.publisher = publisher
        self.jobs = JobService(session_factory, settings)

    def _available(self, now):
        return or_(
            and_(OutboxEvent.status == "PENDING", OutboxEvent.next_attempt_at <= now),
            and_(OutboxEvent.status == "CLAIMED", OutboxEvent.lease_expires_at <= now),
        )

    def claim(self) -> OutboxClaim | None:
        now = utcnow()
        token = uuid4()
        with self.session_factory.begin() as session:
            event = session.scalar(
                select(OutboxEvent)
                .where(self._available(now))
                .order_by(
                    OutboxEvent.next_attempt_at,
                    OutboxEvent.created_at,
                    OutboxEvent.id,
                )
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if event is None:
                return None
            # CAS also guards SQLite tests, whose dialect ignores FOR UPDATE.
            result = session.execute(
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == event.id,
                    self._available(now),
                )
                .values(
                    status="CLAIMED",
                    claim_token=token,
                    lease_expires_at=now + timedelta(seconds=self.settings.outbox_lease_seconds),
                    attempts=OutboxEvent.attempts + 1,
                )
            )
            if result.rowcount != 1:
                return None
            session.refresh(event)
            return OutboxClaim(event.id, event.job_id, token, event.attempts)

    def acknowledge(self, claim: OutboxClaim) -> bool:
        now = utcnow()
        with self.session_factory.begin() as session:
            result = session.execute(
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == claim.event_id,
                    OutboxEvent.status == "CLAIMED",
                    OutboxEvent.claim_token == claim.token,
                    OutboxEvent.lease_expires_at > now,
                )
                .values(
                    status="PUBLISHED",
                    claim_token=None,
                    lease_expires_at=None,
                    published_at=now,
                    last_error_code=None,
                )
            )
            return result.rowcount == 1

    def reject(self, claim: OutboxClaim) -> bool:
        now = utcnow()
        seconds = min(
            3600, self.settings.retry_base_seconds * 2 ** max(0, min(claim.attempt - 1, 10))
        )
        with self.session_factory.begin() as session:
            result = session.execute(
                update(OutboxEvent)
                .where(
                    OutboxEvent.id == claim.event_id,
                    OutboxEvent.status == "CLAIMED",
                    OutboxEvent.claim_token == claim.token,
                    OutboxEvent.lease_expires_at > now,
                )
                .values(
                    status="PENDING",
                    claim_token=None,
                    lease_expires_at=None,
                    next_attempt_at=now + timedelta(seconds=seconds),
                    last_error_code="BROKER_UNAVAILABLE",
                )
            )
            return result.rowcount == 1

    def tick(self, limit: int = 100) -> int:
        self.jobs.reconcile_expired(limit=limit)
        published = 0
        for _ in range(limit):
            claim = self.claim()
            if claim is None:
                break
            try:
                # The broker receives only an opaque job identifier, never media,
                # filesystem paths, request bodies, tokens, or model credentials.
                if callable(self.publisher):
                    self.publisher(str(claim.job_id))
                else:
                    self.publisher.publish(str(claim.job_id))
            except Exception:
                self.reject(claim)
            else:
                published += int(self.acknowledge(claim))
        return published


OutboxDispatcher = Dispatcher
