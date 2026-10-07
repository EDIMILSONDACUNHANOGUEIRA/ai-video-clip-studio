"""The processing worker publishes its hardware view; the API serves it or a labelled fallback."""

import json
from types import SimpleNamespace

import pytest
from test_storage_panel import probes, settings

from backend.api import system
from backend.services import hardware
from backend.services.hardware import (
    MAX_REPORT_BYTES,
    WORKER_REPORT_KEY,
    HardwareCapabilityService,
    publish_worker_report,
    read_worker_report,
)


class FakeRedis:
    def __init__(self, store=None, fail=False):
        self.store = {} if store is None else store
        self.fail = fail

    def __call__(self, url, **_options):
        if self.fail:
            raise ConnectionError("broker unavailable")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def set(self, key, value):
        self.store[key] = value.encode()

    def get(self, key):
        return self.store.get(key)


def worker_settings():
    return SimpleNamespace(**vars(settings()), redis_url=SimpleNamespace(get_secret_value=lambda: "redis://fixture"))


def test_worker_report_round_trips_through_the_broker():
    fake = FakeRedis()
    published = publish_worker_report(
        worker_settings(), redis_factory=fake,
        service=HardwareCapabilityService(settings(), probes=probes(cpus=2)),
    )
    assert published["scope"] == "worker_view" and published["observed_at"]
    assert read_worker_report(worker_settings(), redis_factory=fake) == published
    assert set(fake.store) == {WORKER_REPORT_KEY}


@pytest.mark.parametrize("raw", [
    b"not json", b"[]", json.dumps({"version": "other", "scope": "worker_view", "features": []}).encode(),
    json.dumps({"version": hardware.VERSION, "scope": "service_view", "features": []}).encode(),
    json.dumps({"version": hardware.VERSION, "scope": "worker_view", "features": [{"status": "magic"}]}).encode(),
    b"x" * (MAX_REPORT_BYTES + 1),
])
def test_malformed_or_oversized_reports_are_ignored(raw):
    assert read_worker_report(worker_settings(), redis_factory=FakeRedis({WORKER_REPORT_KEY: raw})) is None


def test_unreachable_broker_means_not_reported():
    assert read_worker_report(worker_settings(), redis_factory=FakeRedis(fail=True)) is None


def test_route_prefers_the_worker_view_and_labels_the_fallback(monkeypatch, client, auth):
    monkeypatch.setattr(system, "read_worker_report", lambda _settings: None)
    fallback = client.get("/v1/system/hardware", headers=auth).json()
    assert fallback["scope"] == "service_view" and "visão da API" in fallback["notes"][0]
    worker = {"version": hardware.VERSION, "scope": "worker_view", "observed_at": "2026-10-06T00:00:00+00:00",
              "hardware": {}, "features": [], "recommendations": [], "notes": []}
    monkeypatch.setattr(system, "read_worker_report", lambda _settings: worker)
    response = client.get("/v1/system/hardware", headers=auth)
    assert response.json() == worker and response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("queues,expected", [({"cpu": 1, "gpu_heavy": 1, "media": 1}, 1), ({"gpu_heavy": 1, "media": 1}, 1), ({"cpu-light": 1, "io_light": 1}, 0), ({"io": 1, "downloads": 1}, 0), ({"motion": 1}, 0), (None, 0)])
def test_only_the_processing_worker_publishes(monkeypatch, queues, expected):
    calls = []
    monkeypatch.setattr(hardware, "publish_worker_report", lambda _settings: calls.append(1))
    sender = SimpleNamespace(app=SimpleNamespace(amqp=SimpleNamespace(queues=SimpleNamespace(consume_from=queues))))
    assert hardware.publish_if_processing(sender, worker_settings) is bool(expected)
    assert len(calls) == expected
    assert hardware.publish_if_processing(object(), worker_settings) is False


def test_publish_failure_never_stops_the_worker(monkeypatch):
    def broken(_settings):
        raise ConnectionError("broker unavailable")

    monkeypatch.setattr(hardware, "publish_worker_report", broken)
    sender = SimpleNamespace(app=SimpleNamespace(amqp=SimpleNamespace(queues=SimpleNamespace(consume_from={"gpu_heavy": 1}))))
    assert hardware.publish_if_processing(sender, worker_settings) is False
