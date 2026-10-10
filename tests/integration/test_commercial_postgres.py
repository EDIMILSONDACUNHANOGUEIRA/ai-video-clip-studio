"""Real PostgreSQL locks and retained schemas; all payment answers remain fictitious/offline."""

import io
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, inspect, select, text
from test_postgres import postgres_state as postgres_state
from test_postgres import seed

from backend.models import Plan, Project, UserQuota, Video, utcnow
from backend.models.commercial import BillingAccount, BillingEvent, RetainedObject
from backend.services import billing, retention
from storage.local import LocalStorageProvider

pytestmark = pytest.mark.postgres


def test_parallel_webhook_replays_publish_once_under_native_owner_lock(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, _, _ = seed(sessions)
    now = int(time.time())
    with sessions.begin() as session:
        session.add(Plan(id="pro", title="Pro"))
        session.add(UserQuota(user_id=owner, plan_id="free"))
        session.add(BillingAccount(user_id=owner, customer_id="cus_fixture"))
    settings = settings.model_copy(update={"deployment_mode": "cloud", "commercial_enabled": True,
        "billing_enabled": True, "stripe_pro_price_id": "price_fixture"})
    class Provider:
        def request(self, method, path):
            if path == "/v1/invoices/in_fixture":
                return {"paid": True, "status": "paid"}
            assert method == "GET" and path == "/v1/subscriptions/sub_fixture"
            return {"id": "sub_fixture", "customer": "cus_fixture", "livemode": False,
                "metadata": {"owner_id": str(owner)}, "status": "active", "latest_invoice": "in_fixture",
                "items": {"data": [{"price": {"id": "price_fixture"}, "current_period_start": now - 100,
                                     "current_period_end": now + 3600}]}}
    provider, barrier = Provider(), Barrier(2)
    incoming = {"id": f"evt_{uuid4().hex}", "type": "customer.subscription.updated", "created": now,
                "data": {"object": {"id": "sub_fixture", "customer": "cus_fixture"}}}
    def process():
        barrier.wait(timeout=5)
        with sessions.begin() as session:
            return billing.process_event(session, settings, provider, incoming)["duplicate"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: process(), range(2)))
    assert sorted(results) == [False, True]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(BillingEvent)) == 1
        assert session.get(UserQuota, owner).plan_id == "pro"


def test_commercial_migrations_reversible_without_changing_historical_source(postgres_state):
    engine, sessions, _, _ = postgres_state
    owner, _, video = seed(sessions)
    with engine.connect() as connection:
        original = connection.execute(text("SELECT storage_key,checksum,bytes FROM videos WHERE id=:id"),
                                      {"id": video}).one()
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0008_account_lifecycle")
    with engine.connect() as connection:
        assert not {"billing_accounts", "billing_events", "retained_objects", "subscription_history"} & set(inspect(connection).get_table_names())
        assert connection.execute(text("SELECT storage_key,checksum,bytes FROM videos WHERE id=:id"),
                                  {"id": video}).one() == original
        assert connection.execute(text("SELECT count(*) FROM users WHERE id=:id"), {"id": owner}).scalar() == 1
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM retained_objects")).scalar() == 0
        assert connection.execute(text("SELECT storage_key,checksum,bytes FROM videos WHERE id=:id"),
                                  {"id": video}).one() == original


def test_retention_does_not_hold_object_while_waiting_for_bundle_project_lock(postgres_state, tmp_path):
    """An exporter holds project -> object; cleanup must never take object -> project."""
    engine, sessions, settings, _ = postgres_state
    owner, project_id, video_id = seed(sessions)
    storage = LocalStorageProvider(tmp_path / "retention-lock-fixture")
    source = storage.put(f"sources/{video_id.hex}.mp4", io.BytesIO(b"synthetic-lock-source"), 100)
    settings = settings.model_copy(update={"deployment_mode": "cloud", "commercial_enabled": True,
        "retention_enabled": True, "retention_delete_enabled": True})
    future, owner_locked = utcnow() + timedelta(days=3), Event()
    with sessions.begin() as session:
        video = session.get(Video, video_id)
        video.storage_key, video.bytes, video.checksum = source.key, source.size, source.checksum
        retention.register_new(session, settings, video, owner, new_publication=True)

    def observe_owner_lock(connection, cursor, statement, parameters, context, many):
        if "FROM users" in statement and "FOR UPDATE" in statement:
            owner_locked.set()

    sqlalchemy_event.listen(engine, "after_cursor_execute", observe_owner_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with sessions.begin() as exporter:
                exporter.scalar(select(Project).where(Project.id == project_id).with_for_update())
                cleanup = pool.submit(retention.run_daily, sessions, settings, storage,
                                      now=future, dry_run=False)
                assert owner_locked.wait(timeout=5)
                # NOWAIT fails immediately if cleanup took the object first, avoiding a test deadlock.
                row = exporter.scalar(select(RetainedObject).where(RetainedObject.resource_id == video_id)
                                      .with_for_update(nowait=True))
                row.lease_until = future + timedelta(minutes=6)
            result = cleanup.result(timeout=10)
        assert result["busy"] == 1 and result["deleted"] == 0
        assert storage.exists(source.key)
    finally:
        sqlalchemy_event.remove(engine, "after_cursor_execute", observe_owner_lock)
