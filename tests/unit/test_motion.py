"""Motion worker contracts: typed requests, engine routing, fallbacks and the overlay cache.

HyperFrames itself runs only in the worker-motion image (tests/integration/test_motion_real.py
and the isolated acceptance); here the browser render is replaced by a fake that writes a file.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from storage import LocalStorageProvider
from workers.engines.router import EditingEngineRouter
from workers.motion import hyperframes
from workers.motion.client import MotionClient, MotionUnavailable, motion_status
from workers.motion.hyperframes import HyperFramesRenderer, MotionError
from workers.motion.lower_third import resolve_lower_third
from workers.motion.schema import HEARTBEAT_KEY, MotionJob, MotionRequest, result_key
from workers.motion.settings import MotionSettings
from workers.tasks.motion import publish_heartbeat, render_motion_overlay

VARIABLES = {"title": "Estúdio Fictício", "subtitle": "Canal de teste", "text_color": "#FFFFFF",
             "accent_color": "#7C5CFF"}
LOWER_THIRD = {**VARIABLES, "duration_us": 4_000_000}


def request(**change):
    return MotionRequest(variables={**VARIABLES, **change.pop("variables", {})}, duration_us=4_000_000, **change)


class FakeRedis:
    def __init__(self, store=None, pushed=None):
        self.store, self.lists, self.ttl = store if store is not None else {}, {}, {}
        self.pushed = list(pushed or [])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key], self.ttl[key] = value, ex

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    def expire(self, key, seconds):
        self.ttl[key] = seconds

    def blpop(self, keys, timeout):
        assert isinstance(timeout, int) and timeout > 0
        return (keys[0], self.pushed.pop(0)) if self.pushed else None


def heartbeat(observed=None, templates=("lower-third-v1",)):
    return json.dumps({"version": "motion-heartbeat-v1", "engine": "hyperframes", "engine_version": "0.8.117",
                       "templates": list(templates),
                       "observed_at": (observed or datetime.now(UTC)).isoformat()})


@pytest.fixture
def motion_settings(tmp_path):
    return MotionSettings(redis_url="redis://127.0.0.1:6379/15", storage_root=tmp_path / "media", _env_file=None)


# ----------------------------------------------------------------------------- typed requests

@pytest.mark.parametrize("change", [
    {"variables": {"title": "<script>alert(1)</script>"}},
    {"variables": {"title": "line\nbreak"}},
    {"variables": {"subtitle": "{\\b1}ass"}},
    {"variables": {"title": ""}},
    {"variables": {"title": "x" * 61}},
    {"variables": {"accent_color": "red"}},
    {"variables": {"html": "<b>"}},
    {"duration_us": 1_000_000},
    {"duration_us": 7_000_000},
    {"template": "../../etc/passwd"},
    {"width": 1920},
])
def test_requests_accept_only_plain_bounded_values(change):
    variables = {**VARIABLES, **change.pop("variables", {})}
    with pytest.raises(ValidationError):
        MotionRequest(variables=variables, **({"duration_us": 4_000_000} | change))


def test_cache_key_is_a_content_address_chosen_by_the_server():
    first, same, other = request(), request(), request(variables={"subtitle": "Outro"})
    assert first.cache_key() == same.cache_key() != other.cache_key()
    assert first.cache_key().startswith("motion/lower-third-v1/") and first.cache_key().endswith(".mov")
    assert first.frame_count == 120
    with pytest.raises(ValidationError):
        MotionJob.model_validate({"request_id": str(uuid4()), "request": first.model_dump(), "key": "x"})


# ----------------------------------------------------------------------------- routing

def test_router_keeps_ffmpeg_unless_hyperframes_is_requested_enabled_and_healthy():
    online = lambda _settings: {"templates": ["lower-third-v1"]}  # noqa: E731
    enabled = SimpleNamespace(motion_enabled=True)
    route = EditingEngineRouter(enabled, status_reader=online).route
    assert route("lower_third").report() == {"operation": "lower_third", "requested": "ffmpeg", "engine": "ffmpeg"}
    assert route("lower_third", "hyperframes").engine == "hyperframes"
    assert route("cut", "hyperframes").report()["fallback_reason"] == "ENGINE_UNSUPPORTED"
    disabled = EditingEngineRouter(SimpleNamespace(motion_enabled=False), status_reader=online)
    assert disabled.route("lower_third", "hyperframes").reason == "MOTION_DISABLED"
    offline = EditingEngineRouter(enabled, status_reader=lambda _settings: None)
    assert offline.route("lower_third", "hyperframes").reason == "MOTION_OFFLINE"
    old = EditingEngineRouter(enabled, status_reader=lambda _settings: {"templates": []})
    assert old.route("lower_third", "hyperframes").reason == "MOTION_TEMPLATE_UNAVAILABLE"


def test_motion_status_requires_a_fresh_well_formed_heartbeat(motion_settings):
    def read(store):
        return motion_status(motion_settings, redis_factory=lambda *a, **k: FakeRedis(store))

    assert read({HEARTBEAT_KEY: heartbeat()})["engine_version"] == "0.8.117"
    assert read({}) is None
    assert read({HEARTBEAT_KEY: heartbeat(datetime.now(UTC) - timedelta(minutes=5))}) is None
    assert read({HEARTBEAT_KEY: "{not json"}) is None
    assert read({HEARTBEAT_KEY: json.dumps({"version": "other"})}) is None

    def unreachable(*_args, **_kwargs):
        raise ConnectionError("broker unavailable")

    assert motion_status(motion_settings, redis_factory=unreachable) is None


# ----------------------------------------------------------------------------- renderer side

class Storage:
    def __init__(self, keys=()):
        self.keys = set(keys)

    def size(self, key):
        return 10 if key in self.keys else None


def test_client_uses_the_cache_without_any_worker(motion_settings):
    wanted = request()
    sent = []
    client = MotionClient(motion_settings, Storage({wanted.cache_key()}), sender=lambda *a, **k: sent.append(a))
    assert client.overlay(wanted, timeout=60) == wanted.cache_key() and sent == []


def test_client_sends_an_expiring_typed_job_and_waits_for_its_result(motion_settings):
    wanted, sent = request(), []
    storage = Storage()

    def sender(name, payload, *, expires_seconds):
        sent.append((name, payload, expires_seconds))
        storage.keys.add(wanted.cache_key())

    redis = FakeRedis(pushed=[json.dumps({"status": "ok", "key": wanted.cache_key()})])
    client = MotionClient(motion_settings, storage, sender=sender, redis_factory=lambda *a, **k: redis)
    assert client.overlay(wanted, timeout=42.9) == wanted.cache_key()
    name, payload, expires = sent[0]
    job = MotionJob.model_validate(payload)
    assert name == "studio.motion.render" and expires == 42 and job.request == wanted


@pytest.mark.parametrize(("pushed", "stored", "code"), [
    ([], False, "MOTION_TIMEOUT"),
    ([json.dumps({"status": "failed", "code": "MOTION_TIMEOUT"})], False, "MOTION_TIMEOUT"),
    ([json.dumps({"status": "failed", "code": "rm -rf /"})], False, "MOTION_RENDER_FAILED"),
    (["not json"], False, "MOTION_RESULT_INVALID"),
    (["__ok__"], False, "MOTION_OVERLAY_MISSING"),
])
def test_client_failures_become_fallback_codes(motion_settings, pushed, stored, code):
    wanted = request()
    pushed = [json.dumps({"status": "ok", "key": wanted.cache_key()}) if p == "__ok__" else p for p in pushed]
    client = MotionClient(motion_settings, Storage(), sender=lambda *a, **k: None,
                          redis_factory=lambda *a, **k: FakeRedis(pushed=pushed))
    with pytest.raises(MotionUnavailable) as caught:
        client.overlay(wanted, timeout=30)
    assert caught.value.code == code
    with pytest.raises(MotionUnavailable) as late:
        client.overlay(wanted, timeout=3)
    assert late.value.code == "MOTION_NO_TIME"


class Client:
    def __init__(self, key=None, cached=None, error=None):
        self.key, self._cached, self.error, self.calls = key, cached, error, 0

    def cached(self, _request):
        return self._cached

    def overlay(self, _request, *, timeout):
        self.calls += 1
        if self.error:
            raise MotionUnavailable(self.error)
        return self.key


def valid_probe(_path):
    return {"streams": [{"codec_type": "video", "codec_name": "png", "pix_fmt": "rgba", "width": 1080,
                         "height": 1920, "nb_frames": "120"}]}


def resolve(settings, storage, workspace, *, client, router=None, style="animated", probe=valid_probe):
    return resolve_lower_third(dict(LOWER_THIRD), style, settings, storage, workspace, budget_seconds=200,
                               probe_json=probe, client=client, router=router)


def test_static_style_never_contacts_the_motion_worker(tmp_path):
    client = Client(error="MOTION_OFFLINE")
    motion, report = resolve(SimpleNamespace(), None, tmp_path, client=client, style="static")
    assert motion is None and report == {"operation": "lower_third", "requested": "ffmpeg", "engine": "ffmpeg"}
    assert client.calls == 0


def test_animated_lower_third_uses_the_overlay_and_falls_back_on_any_failure(tmp_path):
    storage = LocalStorageProvider(tmp_path / "media")
    key = request().cache_key()
    storage.put(key, __import__("io").BytesIO(b"overlay"), 100)
    settings = SimpleNamespace(motion_enabled=True, motion_wait_seconds=120)
    online = EditingEngineRouter(settings, status_reader=lambda _s: {"templates": ["lower-third-v1"]})
    offline = EditingEngineRouter(settings, status_reader=lambda _s: None)
    workspace = tmp_path / "attempt"
    workspace.mkdir()

    motion, report = resolve(settings, storage, workspace, client=Client(key=key), router=online)
    assert report == {"operation": "lower_third", "requested": "hyperframes", "engine": "hyperframes",
                      "cached": False, "template": "lower-third-v1"}
    assert motion["duration_us"] == 4_000_000 and Path(motion["path"]).parent == workspace
    assert Path(motion["path"]).read_bytes() == b"overlay"

    # A stored overlay stays usable while the worker is offline.
    motion, report = resolve(settings, storage, workspace, client=Client(cached=key), router=offline)
    assert motion is not None and report["cached"] is True

    for client, router, reason in ((Client(key=key), offline, "MOTION_OFFLINE"),
                                   (Client(error="MOTION_TIMEOUT"), online, "MOTION_TIMEOUT"),
                                   (Client(key="motion/lower-third-v1/missing.mov"), online, "MOTION_OVERLAY_MISSING")):
        motion, report = resolve(settings, storage, workspace, client=client, router=router)
        assert motion is None and report["engine"] == "ffmpeg" and report["fallback_reason"] == reason

    wrong = lambda _path: {"streams": [{"codec_type": "video", "codec_name": "h264"}]}  # noqa: E731
    motion, report = resolve(settings, storage, workspace, client=Client(key=key), router=online, probe=wrong)
    assert motion is None and report["fallback_reason"] == "MOTION_OVERLAY_INVALID"


# ----------------------------------------------------------------------------- motion worker side

class Renderer:
    def __init__(self, fail=None):
        self.fail, self.calls = fail, 0

    def render(self, wanted, workspace):
        self.calls += 1
        if self.fail:
            raise MotionError(self.fail)
        path = Path(workspace) / "overlay.mov"
        path.write_bytes(b"rendered-" + wanted.cache_key().encode())
        return path


def test_worker_stores_under_its_own_key_signals_and_reuses_the_cache(motion_settings, tmp_path):
    storage = LocalStorageProvider(tmp_path / "store")
    redis, renderer, job = FakeRedis(), Renderer(), MotionJob(request_id=uuid4(), request=request())
    factory = lambda *a, **k: redis  # noqa: E731
    outcome = render_motion_overlay(job.model_dump(mode="json"), motion_settings, storage=storage,
                                    renderer=renderer, redis_factory=factory)
    key = job.request.cache_key()
    assert outcome == {"status": "ok", "key": key} and storage.size(key) > 0
    assert json.loads(redis.lists[result_key(job.request_id)][0]) == outcome
    assert redis.ttl[result_key(job.request_id)] == 600
    render_motion_overlay(job.model_dump(mode="json"), motion_settings, storage=storage, renderer=renderer,
                          redis_factory=factory)
    assert renderer.calls == 1


def test_worker_failure_is_signalled_and_never_stored(motion_settings, tmp_path):
    storage = LocalStorageProvider(tmp_path / "store")
    redis, job = FakeRedis(), MotionJob(request_id=uuid4(), request=request())
    outcome = render_motion_overlay(job.model_dump(mode="json"), motion_settings, storage=storage,
                                    renderer=Renderer(fail="MOTION_TIMEOUT"), redis_factory=lambda *a, **k: redis)
    assert outcome == {"status": "failed", "code": "MOTION_TIMEOUT"}
    assert storage.size(job.request.cache_key()) is None
    assert json.loads(redis.lists[result_key(job.request_id)][0])["code"] == "MOTION_TIMEOUT"
    with pytest.raises(ValidationError):
        render_motion_overlay({"request_id": str(uuid4()), "request": {"template": "x"}}, motion_settings,
                              storage=storage, renderer=Renderer(), redis_factory=lambda *a, **k: redis)


def test_heartbeat_is_published_only_by_a_ready_runtime(motion_settings):
    redis = FakeRedis()
    ready = SimpleNamespace(ready=lambda: True, version=lambda: "0.8.117")
    assert publish_heartbeat(motion_settings, renderer=ready, redis_factory=lambda *a, **k: redis)
    document = json.loads(redis.store[HEARTBEAT_KEY])
    assert document["templates"] == ["lower-third-v1"] and redis.ttl[HEARTBEAT_KEY] == 30
    missing = SimpleNamespace(ready=lambda: False, version=lambda: "0.8.117")
    assert publish_heartbeat(motion_settings, renderer=missing, redis_factory=lambda *a, **k: FakeRedis()) is False


def test_template_receives_text_only_through_the_variables_file(motion_settings, tmp_path):
    renderer = HyperFramesRenderer(motion_settings)
    wanted = request(variables={"title": "Título & Cia — 100%", "subtitle": "Olá \"mundo\""})
    project, variables = renderer._project(wanted, tmp_path)
    html = (project / "index.html").read_text(encoding="utf-8")
    assert "Título & Cia" not in html and "__DURATION_S__" not in html and 'data-duration="4.000"' in html
    assert "3.650s" in html and "data-no-timeline" in html
    assert json.loads(variables.read_text(encoding="utf-8")) == wanted.variables.model_dump()
    assert sorted(p.name for p in (project / "fonts").iterdir()) == ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"]
    assert "http" not in html.replace("http-equiv", "")


def test_cli_runs_with_fixed_arguments_and_a_minimal_environment(motion_settings, tmp_path, monkeypatch):
    calls = []

    def fake_run(arguments, *, timeout, env, cwd, code):
        calls.append((arguments, env))
        raise MotionError("STOP")

    monkeypatch.setenv("STUDIO_DATABASE_URL", "postgresql+psycopg://secret@db/studio")
    monkeypatch.setattr(hyperframes, "_run", fake_run)
    with pytest.raises(MotionError):
        HyperFramesRenderer(motion_settings).render(request(), tmp_path)
    arguments, env = calls[0]
    assert arguments[2:4] == ["render", str(tmp_path / "project")] and "--strict" in arguments
    assert "--strict-variables" in arguments and "png-sequence" in arguments
    assert not any(VARIABLES["title"] in part for part in arguments)
    assert env["HYPERFRAMES_NO_TELEMETRY"] == "1" and env["DO_NOT_TRACK"] == "1"
    assert not any("STUDIO_" in name or "secret" in value for name, value in env.items())


# ----------------------------------------------------------------------------- compositor input

def test_renderer_accepts_only_a_bounded_local_mov_overlay(tmp_path):
    from workers.rendering.clips import _branding
    from workers.rendering.media import MediaError

    overlay = tmp_path / "lower-third.mov"
    overlay.write_bytes(b"mov")
    _, lower, motion = _branding({"lower_third": dict(LOWER_THIRD),
                                  "motion_lower_third": {"path": overlay, "duration_us": 4_000_000}})
    assert motion["path"] == overlay.resolve() and lower["title"] == VARIABLES["title"]
    for bad in ({"path": overlay, "duration_us": 9_000_000}, {"path": overlay, "duration_us": 4_000_000, "x": 1},
                {"path": tmp_path / "missing.mov", "duration_us": 4_000_000},
                {"path": overlay.with_suffix(".png"), "duration_us": 4_000_000}):
        if bad["path"].suffix == ".png":
            bad["path"].write_bytes(b"png")
        with pytest.raises(MediaError):
            _branding({"motion_lower_third": bad})
    assert _branding(None) == (None, None, None)
