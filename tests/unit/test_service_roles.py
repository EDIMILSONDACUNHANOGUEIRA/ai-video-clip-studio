"""Service split (docs/SERVICE_SPLIT.md): queues per machine role, role images and compose wiring."""

import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

from workers import queue as queues
from workers.serve import command

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_service_dependencies import imports, lock_names, module_file  # noqa: E402

DOCKERFILES = {name: ROOT / "infra" / "docker" / f"{name}.Dockerfile"
               for name in ("api", "worker-cpu", "worker-io", "worker-motion", "worker-gpu", "comfy", "web", "gateway")}
PYTHON_IMAGES = ("api", "worker-cpu", "worker-io", "worker-motion", "worker-gpu", "comfy")
# These two install their last lock in the final stage on purpose: both build FROM the same
# cuda-base stage so the PyTorch/CUDA layer is stored once.
SHARED_CUDA_BASE = ("worker-gpu", "comfy")


def compose():
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


# ----------------------------------------------------------------------------- queues

def consumers(queue_name):
    return [role for role, names in queues.ROLE_QUEUES.items() if queue_name in names]


def test_every_routed_task_has_exactly_one_consuming_role():
    for pattern, queue_name in queues.TASK_ROUTES.items():
        assert len(consumers(queue_name)) == 1, (pattern, queue_name)
    assert consumers(queues.QUEUE_CPU) == ["cpu"] and consumers(queues.QUEUE_MOTION) == ["motion"]


def test_legacy_queue_names_stay_consumed_by_their_new_role():
    for old, new in queues.LEGACY_QUEUES.items():
        assert consumers(old) == consumers(new), old
    assert set(queues.ROLE_QUEUES) | {"all"} == set(queues.ROLE_TASK_MODULES)


@pytest.mark.parametrize(("task", "queue_name"), [
    ("studio.ingest", "cpu"), ("studio.rendering", "cpu"), ("studio.reframing.face", "cpu"),
    ("studio.scoring", "cpu-light"), ("studio.llm.summarize", "cpu-light"),
    ("studio.music_validation", "cpu-light"), ("studio.download_video", "io"), ("studio.assets", "io"),
    ("studio.motion.render", "motion"), ("studio.gpu.run", "gpu"),
])
def test_routes(settings, task, queue_name):
    app = queues.create_celery(settings)
    assert app.amqp.router.route({}, task)["queue"].name == queue_name
    assert any(fnmatchcase(task, pattern) for pattern in queues.TASK_ROUTES)


def test_each_queue_has_its_own_exchange_so_messages_never_fan_out(settings):
    app = queues.create_celery(settings)
    declared = app.amqp.queues
    assert set(declared) == {name for names in queues.ROLE_QUEUES.values() for name in names}
    for name, queue in declared.items():
        assert (queue.exchange.name, queue.exchange.type, queue.routing_key) == (f"studio.{name}", "direct", name)
    assert len({queue.exchange.name for queue in declared.values()}) == len(declared)


def test_motion_role_imports_only_its_own_tasks():
    assert queues.ROLE_TASK_MODULES["motion"] == ("workers.tasks.motion_entry",)
    assert "workers.tasks.motion_entry" not in queues.ROLE_TASK_MODULES["cpu"]


def test_serve_builds_the_worker_command_for_a_role():
    arguments = command("cpu-light")
    assert arguments[1:6] == ["-m", "celery", "-A", "workers.celery_app:app", "worker"]
    assert arguments[arguments.index("-Q") + 1] == "cpu-light,io_light"
    assert "--hostname=cpu-light@%h" in arguments and "--concurrency=1" in arguments
    assert command("gpu")[command("gpu").index("-Q") + 1] == "gpu"
    with pytest.raises(SystemExit):
        command("quantum")


def test_task_sender_refuses_unknown_tasks_and_sets_an_expiry(settings, monkeypatch):
    sent = []

    class FakeCelery:
        def send_task(self, name, args, expires):
            sent.append((name, args, expires))

    monkeypatch.setattr(queues, "create_celery", lambda _settings: FakeCelery())
    send = queues.make_task_sender(settings)
    send("studio.motion.render", {"request_id": "x"}, expires_seconds=90)
    assert sent == [("studio.motion.render", [{"request_id": "x"}], 90)]
    with pytest.raises(ValueError):
        send("celery.backend_cleanup", {}, expires_seconds=10)


# ----------------------------------------------------------------------------- images

def stages(text):
    return re.split(r"^FROM ", text, flags=re.M)[1:]


def test_service_images_are_pinned_and_install_locks_before_code():
    for name, path in DOCKERFILES.items():
        text = path.read_text(encoding="utf-8")
        for line in re.findall(r"^FROM (\S+)", text, flags=re.M):
            assert "@sha256:" in line or line in {"node", "scratch", "cuda-base"} or line.startswith(("sources-", "python-deps")), (name, line)
        assert not re.search(r"^COPY \. ", text, flags=re.M), name
        if name in PYTHON_IMAGES:
            final = stages(text)[-1]
            if name not in SHARED_CUDA_BASE:
                assert "pip install" not in final, name  # dependencies come from a build stage
            assert re.search(r"--require-hashes", text), name
            lock = text.index("requirements")
            markers = [text.index(f"COPY {part}") for part in ("backend/", "workers/", "storage/") if f"COPY {part}" in text]
            markers += [text.index(m) for m in ("COPY --from=sources", "COPY --from=comfy-source") if m in text]
            assert lock < min(markers), name


def test_gpu_and_comfy_share_a_byte_identical_cuda_base():
    def base(name):
        text = DOCKERFILES[name].read_text(encoding="utf-8")
        return text[text.index("# --- Shared CUDA base"):text.index("# --- End of the shared CUDA base. ---")]

    assert base("worker-gpu").replace("comfy.Dockerfile", "X").replace("worker-gpu.Dockerfile", "X") == \
        base("comfy").replace("comfy.Dockerfile", "X").replace("worker-gpu.Dockerfile", "X")
    comfy = DOCKERFILES["comfy"].read_text(encoding="utf-8")
    for flag in ("--offline", "--disable-api-nodes", "--disable-partner-nodes", "--disable-all-custom-nodes",
                 "--disable-metadata", "--models-directory"):
        assert f'"{flag}"' in comfy, flag
    assert "COMFYUI_SHA256=" in comfy and "checksum mismatch" in comfy


def copied_sources(text):
    return [source for line in re.findall(r"^COPY (?!--from)(.+)$", text, flags=re.M) for source in line.split()[:-1]]


def test_python_images_carry_no_docs_tests_or_web():
    for name in PYTHON_IMAGES:
        text = DOCKERFILES[name].read_text(encoding="utf-8")
        # The API's test variant (sources-true) is the only stage allowed to add tests.
        runtime = text if name != "api" else text.split("FROM sources-false AS sources-true")[0] + text.split(
            "FROM sources-${STUDIO_INSTALL_TEST_DEPS} AS sources")[1]
        for source in copied_sources(runtime):
            first = source.strip("/").split("/")[0]
            assert first not in {"docs", "apps", "tests", "work", "models-cache", "scripts", "."}, (name, source)
    api = DOCKERFILES["api"].read_text(encoding="utf-8")
    assert "requirements-api.lock" in api
    # FFmpeg is installed only in the test variant of the API image.
    assert re.search(r'if \[ "\$STUDIO_INSTALL_TEST_DEPS" = "true" \]; then \\\s+apt-get update && apt-get install -y --no-install-recommends ffmpeg',
                     stages(api)[-1])


def test_role_images_start_their_role():
    for name, role in (("worker-cpu", "cpu"), ("worker-io", "io"), ("worker-motion", "motion")):
        text = DOCKERFILES[name].read_text(encoding="utf-8")
        assert f'CMD ["python", "-m", "workers.serve", "{role}"]' in text, name


def motion_copies():
    text = DOCKERFILES["worker-motion"].read_text(encoding="utf-8")
    copied = []
    for line in re.findall(r"^COPY (?!--from)(.+)$", stages(text)[-1], flags=re.M):
        *sources, target = line.split()
        for source in sources:
            copied.append(source if not source.endswith("/") else source)
    return copied


def covered(path, copied):
    relative = path.relative_to(ROOT).as_posix()
    return any(relative == item or (item.endswith("/") and relative.startswith(item)) for item in copied)


def test_motion_image_contains_everything_the_motion_role_imports():
    entries = ["workers.celery_app", "workers.serve", "workers.tasks.motion_entry", "workers.motion.settings",
               "storage.s3"]
    executed = ("workers.motion", "workers.tasks.motion", "storage")  # their lazy imports run there
    seen, third, pending = set(), set(), list(entries)
    while pending:
        name = pending.pop()
        if name in seen or module_file(name) is None:
            continue
        seen.add(name)
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        follow_lazy = name.startswith(executed)
        for target, module_level in imports(name, module_file(name)):
            if not module_level and not follow_lazy:
                continue
            root = target.split(".")[0]
            if root in {"backend", "workers", "storage"}:
                pending.append(target)
            elif root not in sys.stdlib_module_names and root != "__future__":
                third.add(root)
    copied = motion_copies()
    missing = sorted(str(module_file(name).relative_to(ROOT)) for name in seen if not covered(module_file(name), copied))
    assert missing == []
    installed = lock_names("requirements-motion.lock")
    assert {root.replace("_", "-").lower() for root in third} <= installed | {"pydantic-settings"}
    assert "workers/captions/fonts/" in copied and "workers/motion/" in copied
    assert not {"sqlalchemy", "psycopg", "fastapi", "numpy", "cv2"} & third


# ----------------------------------------------------------------------------- compose

def test_compose_builds_each_service_from_its_role_image():
    services = compose()
    expected = {"api": "api", "worker": "worker-cpu", "io_worker": "worker-cpu", "download_worker": "worker-io",
                "web": "web", "gateway": "gateway", "worker_motion": "worker-motion", "worker_gpu": "worker-gpu",
                "comfy": "comfy", "worker_generative": "worker-cpu"}
    for service, image in expected.items():
        assert services[service]["build"]["dockerfile"] == f"infra/docker/{image}.Dockerfile", service
        assert (ROOT / services[service]["build"]["dockerfile"]).is_file()
    assert services["io_worker"]["command"] == ["python", "-m", "workers.serve", "cpu-light"]


def test_motion_worker_is_optional_isolated_and_has_no_database_or_api_secrets():
    service = compose()["worker_motion"]
    assert service["profiles"] == ["motion"] and service["networks"] == ["studio_private"]
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"] and "ports" not in service
    assert set(service["environment"]) == {"STUDIO_DEPLOYMENT_MODE", "STUDIO_REDIS_URL", "STUDIO_STORAGE_ROOT",
                                           "STUDIO_BROKER_VISIBILITY_TIMEOUT", "STUDIO_MOTION_RENDER_TIMEOUT_SECONDS"}
    environment = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["x-studio-environment"]
    assert environment["STUDIO_MOTION_ENABLED"] == "${STUDIO_MOTION_ENABLED:-false}"


def test_gpu_and_comfy_services_are_optional_internal_and_hold_no_secrets():
    services = compose()
    for name, profile in (("worker_gpu", "gpu"), ("comfy", "comfy")):
        service = services[name]
        assert service["profiles"] == [profile] and service["networks"] == ["studio_private"], name
        assert service["read_only"] is True and service["cap_drop"] == ["ALL"] and "ports" not in service, name
        environment = service.get("environment") or {}
        assert not {"STUDIO_DATABASE_URL", "STUDIO_LOCAL_API_TOKEN", "STUDIO_SESSION_SECRET"} & set(environment), name
        assert service["deploy"]["resources"]["reservations"]["devices"][0]["capabilities"] == ["gpu"], name
    models = services["comfy"]["volumes"][0]
    assert models["target"] == "/models/comfy" and models["read_only"] is True
    generative = services["worker_generative"]
    assert generative["profiles"] == ["comfy"] and generative["command"] == ["python", "-m", "workers.serve", "generative"]
    environment = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["x-studio-environment"]
    assert environment["STUDIO_GPU_OFFLOAD_ENABLED"] == "${STUDIO_GPU_OFFLOAD_ENABLED:-false}"
    assert environment["STUDIO_GENERATIVE_ENABLED"] == "${STUDIO_GENERATIVE_ENABLED:-false}"


def test_gpu_role_imports_only_packages_of_its_locks():
    """Module-level imports of the GPU worker plus everything its child processes import."""
    entries = ["workers.celery_app", "workers.tasks.gpu_entry", "workers.gpu.settings", "workers.advanced.segmentation_worker",
               "workers.semantic.runtime", "workers.advanced.restoration"]
    executed = ("workers.gpu", "workers.tasks.gpu", "workers.advanced.segmentation_worker", "workers.semantic.runtime",
                "workers.advanced.restoration")
    seen, third, pending = set(), set(), list(entries)
    while pending:
        name = pending.pop()
        if name in seen or module_file(name) is None:
            continue
        seen.add(name)
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        for target, module_level in imports(name, module_file(name)):
            if not module_level and not name.startswith(executed):
                continue
            root = target.split(".")[0]
            if root in {"backend", "workers", "storage"}:
                pending.append(target)
            elif root not in sys.stdlib_module_names and root != "__future__":
                third.add(root)
    installed = lock_names("requirements-gpu.lock") | lock_names("requirements-cuda.lock")
    aliases = {"PIL": "pillow", "cv2": "opencv-python-headless", "yaml": "pyyaml", "open_clip": "open-clip-torch",
               "pydantic_settings": "pydantic-settings", "sam2": None, "hydra": "hydra-core"}
    missing = {root for root in third if aliases.get(root, root.replace("_", "-").lower()) not in installed and aliases.get(root, 1) is not None}
    assert missing == set(), missing  # sam2 comes from the verified, mounted source bundle
    assert not {"sqlalchemy", "psycopg", "fastapi", "boto3"} & third
