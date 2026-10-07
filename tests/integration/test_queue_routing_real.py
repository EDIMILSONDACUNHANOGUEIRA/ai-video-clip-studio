"""Real Redis broker: a task message reaches only its own role queue, even after every role's
worker declared its queues (bare queues on Celery's default exchange used to fan out to all).

Opt-in with the disposable test broker (STUDIO_TEST_REDIS_URL). Queue names get a unique prefix
and only those keys are removed afterwards.
"""

import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr

pytestmark = pytest.mark.queue


def test_each_route_delivers_to_exactly_one_queue(monkeypatch):
    url = os.environ.get("STUDIO_TEST_REDIS_URL")
    if not url:
        pytest.skip("Real routing test requires the explicit disposable Redis URL.")
    import redis

    from workers import queue as queues

    tag = "t" + uuid4().hex[:10]
    renamed = {name: f"{tag}-{name}" for names in queues.ROLE_QUEUES.values() for name in names}
    monkeypatch.setattr(queues, "ROLE_QUEUES", {role: tuple(renamed[name] for name in names)
                                                for role, names in queues.ROLE_QUEUES.items()})
    monkeypatch.setattr(queues, "TASK_ROUTES", {task: renamed[name] for task, name in queues.TASK_ROUTES.items()})
    monkeypatch.setattr(queues, "QUEUE_CPU", renamed["cpu"])
    app = queues.create_celery(SimpleNamespace(redis_url=SecretStr(url), broker_visibility_timeout=7200,
                                               execution_timeout=600))
    client = redis.Redis.from_url(url)
    try:
        with app.connection_for_write() as connection:
            channel = connection.default_channel
            for queue in app.amqp.queues.values():  # what each role's worker does at startup
                queue(channel).declare()
        for task, expected in (("studio.ingest", "cpu"), ("studio.rendering", "cpu"),
                               ("studio.scoring", "cpu-light"), ("studio.music_validation", "cpu-light"),
                               ("studio.download_video", "io"), ("studio.assets", "io"),
                               ("studio.motion.render", "motion")):
            before = {name: client.llen(name) for name in renamed.values()}
            app.send_task(task, args=["fixture"])
            grown = [name for name in renamed.values() if client.llen(name) != before[name]]
            assert grown == [renamed[expected]], (task, grown)
    finally:
        keys = [*renamed.values(), *client.keys(f"_kombu.binding.studio.{tag}-*")]
        if keys:
            client.delete(*keys)
        client.close()
        app.close()
