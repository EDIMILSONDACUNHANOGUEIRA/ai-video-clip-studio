"""Generative video contracts: catalog, approved workflows, ComfyUI client, availability, the
asset job and its API. ComfyUI itself is replaced by fakes (no model weights are installed)."""

import json
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError
from test_ai_edit_api import ready
from test_assets import fake_normalizer

from backend.models import MediaArtifact
from workers.generative import service as generative_service
from workers.generative.catalog import PROVIDERS
from workers.generative.comfy import ComfyClient, ComfyError
from workers.generative.service import (
    GenerativeUnavailable,
    contract_mismatches,
    generate,
    provider_status,
)
from workers.generative.workflows import BUILDERS, GenerationParameters, required_inputs
from workers.queue import task_for_pipeline

PARAMS = GenerationParameters(prompt="city skyline at night", duration_s=3, seed=7)


def object_info_for(*providers):
    """A fake /object_info declaring exactly the inputs the approved graphs set (all required)."""
    info = {}
    for provider in providers:
        graph = BUILDERS[provider.workflow](PARAMS, "x.png", {m.folder: m.name for m in provider.models})
        for node, inputs in required_inputs(graph).items():
            info.setdefault(node, {"input": {"required": {}, "optional": {}}})["input"]["required"].update({name: ["X"] for name in inputs})
    return info


class FakeComfy:
    def __init__(self, *, online=True, info=None, models=None, video=b"\x00\x00\x00\x18ftypmp42video"):
        self.online, self.info, self.models_by_folder, self.video = online, info, models or {}, video
        self.uploaded, self.graphs = [], []

    def system(self):
        if not self.online:
            raise ComfyError("COMFY_UNREACHABLE")
        return {"devices": [{"name": "cuda:0", "vram_total": 6 * 1024**3}]}

    def object_info(self):
        return self.info

    def models(self, folder):
        return self.models_by_folder.get(folder, [])

    def upload_image(self, content, *, mime):
        self.uploaded.append((content, mime))
        return "studio-upload.png"

    def submit(self, graph):
        self.graphs.append(graph)
        return "prompt-1"

    def wait(self, prompt_id, *, deadline, check=lambda: None):
        return {"91": {"images": [{"filename": "studio_00001.mp4", "subfolder": "", "type": "output"}]}}

    def video_output(self, outputs, *, max_bytes):
        return self.video


class Settings:
    def __init__(self, enabled=True, providers=("wan21_vace_1_3b",)):
        self.generative_enabled, self.generative_providers = enabled, list(providers)
        self.generative_timeout_seconds = 60


# ----------------------------------------------------------------------------- catalog and workflows

def test_catalog_only_runs_approved_core_workflows():
    runnable = {p.id for p in PROVIDERS.values() if p.workflow}
    assert runnable == {"wan22_ti2v_5b", "wan21_vace_1_3b", "ltxv_i2v"}
    for provider in PROVIDERS.values():
        assert provider.license and provider.license_url.startswith("https://") and provider.commercial_use in {"allowed", "conditional", "restricted"}
        assert (provider.workflow is None) == bool(provider.custom_nodes)


@pytest.mark.parametrize("provider_id", ["wan22_ti2v_5b", "wan21_vace_1_3b", "ltxv_i2v"])
def test_graphs_link_only_existing_nodes_and_keep_user_text_in_the_prompt(provider_id):
    provider = PROVIDERS[provider_id]
    graph = BUILDERS[provider.workflow](PARAMS, "studio-upload.png", {m.folder: m.name for m in provider.models})
    for node in graph.values():
        for value in node["inputs"].values():
            if isinstance(value, list):
                assert value[0] in graph and isinstance(value[1], int)
    texts = [n["inputs"]["text"] for n in graph.values() if n["class_type"] == "CLIPTextEncode"]
    assert PARAMS.prompt in texts and set(required_inputs(graph)) <= set(provider.nodes) | {"CLIPLoader"}
    lengths = [n["inputs"]["length"] for n in graph.values() if "length" in n["inputs"]]
    assert lengths and all(length % 4 == 1 for length in lengths)
    serialized = json.dumps(graph)
    assert "studio-upload.png" in serialized and "/" not in "".join(m.name for m in provider.models)


@pytest.mark.parametrize("change", [{"prompt": "<script>"}, {"prompt": "x" * 301}, {"duration_s": 9}, {"seed": -1},
                                    {"prompt": "ok prompt", "steps": 200}])
def test_generation_parameters_are_bounded(change):
    with pytest.raises(ValidationError):
        GenerationParameters(**({"prompt": "ok prompt", "seed": 1} | change))


def test_contract_check_reports_unknown_and_unset_inputs():
    provider = PROVIDERS["wan21_vace_1_3b"]
    info = object_info_for(provider)
    assert contract_mismatches(provider, info) == []
    info["KSampler"]["input"]["required"].pop("cfg")
    info["KSampler"]["input"]["required"]["noise_seed"] = ["INT"]
    problems = contract_mismatches(provider, info)
    assert "KSampler.cfg:unknown" in problems and "KSampler.noise_seed:not_set" in problems
    assert "WanVaceToVideo:missing" in contract_mismatches(provider, {k: v for k, v in info.items() if k != "WanVaceToVideo"})


# ----------------------------------------------------------------------------- availability and generation

def test_status_explains_why_each_provider_is_unavailable():
    vace = PROVIDERS["wan21_vace_1_3b"]
    models = {m.folder: [m.name] for m in vace.models}
    ready_status = provider_status(Settings(), FakeComfy(info=object_info_for(vace), models=models))["providers"]
    assert ready_status["wan21_vace_1_3b"]["available"] and ready_status["wan21_vace_1_3b"]["vram_sufficient"] is False
    assert ready_status["wan22_ti2v_5b"]["reason"] == "PROVIDER_NOT_ENABLED"
    everything = Settings(providers=PROVIDERS)
    status = provider_status(everything, FakeComfy(info=object_info_for(vace), models=models))["providers"]
    assert status["framepack_i2v"]["reason"] == "CUSTOM_NODES_NOT_INSTALLED"
    assert status["wan_move"]["reason"] == "CUSTOM_NODES_NOT_INSTALLED"
    assert status["ltxv_i2v"]["reason"] == "COMFY_WORKFLOW_INCOMPATIBLE"  # its nodes are absent here
    missing = provider_status(Settings(), FakeComfy(info=object_info_for(vace), models={}))["providers"]["wan21_vace_1_3b"]
    assert missing["reason"] == "MODEL_NOT_INSTALLED" and len(missing["missing_models"]) == 3
    assert provider_status(Settings(), FakeComfy(online=False))["providers"]["wan21_vace_1_3b"]["reason"] == "COMFY_OFFLINE"
    assert provider_status(Settings(enabled=False), FakeComfy(info=object_info_for(vace), models=models))["providers"]["wan21_vace_1_3b"]["reason"] == "PROVIDER_NOT_ENABLED"


def test_generate_submits_only_the_approved_graph():
    vace = PROVIDERS["wan21_vace_1_3b"]
    comfy = FakeComfy(info=object_info_for(vace), models={m.folder: [m.name] for m in vace.models})
    content = generate(Settings(), "wan21_vace_1_3b", PARAMS, b"\x89PNG frame", "image/png", client=comfy, max_bytes=1000)
    assert content.startswith(b"\x00\x00\x00\x18ftyp") and comfy.uploaded == [(b"\x89PNG frame", "image/png")]
    assert comfy.graphs[0] == BUILDERS["wan_vace_reference"](PARAMS, "studio-upload.png", {m.folder: m.name for m in vace.models})
    with pytest.raises(GenerativeUnavailable) as caught:
        generate(Settings(), "wan21_vace_1_3b", PARAMS, b"x", "image/png", client=FakeComfy(online=False), max_bytes=1000)
    assert caught.value.code == "COMFY_OFFLINE"


# ----------------------------------------------------------------------------- HTTP client

def comfy_with(handler):
    return ComfyClient("http://comfy:8188", transport=httpx.MockTransport(handler))


def test_client_rejects_unsafe_configuration_and_names():
    for url in ("file:///etc", "http://user:pw@comfy:8188", "http://comfy:8188/api", "ftp://comfy"):
        with pytest.raises(ComfyError):
            ComfyClient(url)
    assert comfy_with(lambda r: httpx.Response(200, json=["a.safetensors", 3])).models("vae") == ["a.safetensors"]
    with pytest.raises(ComfyError):
        comfy_with(lambda r: httpx.Response(200, json=[])).models("../../etc")
    with pytest.raises(ComfyError):
        comfy_with(lambda r: httpx.Response(200, json={"name": "../evil.png"})).upload_image(b"x", mime="image/png")
    with pytest.raises(ComfyError):
        comfy_with(lambda r: httpx.Response(200, json={"prompt_id": "p", "node_errors": {"1": "bad"}})).submit({})
    with pytest.raises(ComfyError):
        comfy_with(lambda r: httpx.Response(302, headers={"location": "http://elsewhere"})).system()


def test_client_waits_downloads_bounded_output_and_interrupts_on_timeout():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/history/p1":
            return httpx.Response(200, json={"p1": {"status": {"completed": True}, "outputs": {
                "9": {"images": [{"filename": "../../etc/passwd", "subfolder": "", "type": "output"},
                                 {"filename": "studio_00001.mp4", "subfolder": "studio", "type": "output"}]}}}})
        if request.url.path == "/view":
            assert request.url.params["filename"] == "studio_00001.mp4"
            return httpx.Response(200, content=b"video-bytes")
        return httpx.Response(200, json={})

    client = comfy_with(handler)
    outputs = client.wait("p1", deadline=1e18, sleep=lambda _s: None)
    assert client.video_output(outputs, max_bytes=100) == b"video-bytes"
    with pytest.raises(ComfyError) as large:
        client.video_output(outputs, max_bytes=3)
    assert large.value.code == "COMFY_OUTPUT_TOO_LARGE"
    pending = comfy_with(lambda r: (seen.append((r.method, r.url.path)), httpx.Response(200, json={}))[1])
    ticks = iter([0.0, 10.0])
    with pytest.raises(ComfyError) as late:
        pending.wait("p2", deadline=5.0, clock=lambda: next(ticks), sleep=lambda _s: None)
    assert late.value.code == "COMFY_TIMEOUT" and ("POST", "/interrupt") in seen and ("POST", "/free") in seen


# ----------------------------------------------------------------------------- job and API

def test_generative_pipeline_never_goes_to_the_download_worker():
    assert task_for_pipeline("asset_generative") == "studio.generative"
    assert task_for_pipeline("asset_search") == "studio.assets"


@pytest.fixture
def generative_settings(settings):
    settings.generative_enabled, settings.generative_providers = True, ["wan21_vace_1_3b"]
    return settings


def test_api_requires_enabled_available_provider_and_acknowledged_licence(client, auth, project_id, mp4_header,
                                                                          application, generative_settings, monkeypatch):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    url = f"/v1/clips/{clip_id}/generative-assets"
    body = {"provider": "wan21_vace_1_3b", "prompt": "city skyline at night", "duration_s": 3, "frame_us": 1_000_000,
            "license_acknowledged": True}
    headers = auth | {"Idempotency-Key": "gen-1"}
    monkeypatch.setattr(generative_service, "read_status", lambda _s: None)
    offline = client.post(url, headers=headers, json=body)
    assert offline.status_code == 409 and offline.json()["error"]["code"] == "GENERATIVE_OFFLINE"
    assert client.post(url, headers=headers, json=body | {"license_acknowledged": False}).status_code == 422
    assert client.post(url, headers=headers, json=body | {"provider": "wan22_ti2v_5b"}).json()["error"]["code"] == "PROVIDER_NOT_ENABLED"
    monkeypatch.setattr(generative_service, "read_status", lambda _s: {"providers": {"wan21_vace_1_3b": {"available": True}}})
    accepted = client.post(url, headers=headers, json=body)
    assert accepted.status_code == 202 and accepted.json()["scope"] == "asset_generative"
    status = client.get("/v1/system/generative", headers=auth).json()
    vace = next(p for p in status["providers"] if p["id"] == "wan21_vace_1_3b")
    assert status["fallback"] == "traditional_broll" and vace["license"] == "Apache-2.0"
    generative_settings.generative_enabled = False
    assert client.post(url, headers=auth | {"Idempotency-Key": "gen-2"}, json=body).json()["error"]["code"] == "GENERATIVE_DISABLED"


def test_job_stores_a_generated_asset_with_provenance(client, auth, project_id, mp4_header, application,
                                                     generative_settings, monkeypatch):
    from workers.tasks import generative as job_module

    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    monkeypatch.setattr(generative_service, "read_status", lambda _s: {"providers": {"wan21_vace_1_3b": {"available": True}}})
    body = {"provider": "wan21_vace_1_3b", "prompt": "city skyline at night", "duration_s": 3, "frame_us": 0,
            "license_acknowledged": True}
    job = client.post(f"/v1/clips/{clip_id}/generative-assets", headers=auth | {"Idempotency-Key": "gen-job"}, json=body).json()
    monkeypatch.setattr(job_module, "clip_frame", lambda *a, **k: b"\x89PNG\r\n\x1a\nframe")
    calls = []

    def generator(settings, provider, parameters, image, mime, **kwargs):
        calls.append((provider, parameters.prompt, image, mime))
        return b"generated-mp4"

    job_module.process_generative_job(job["id"], generative_settings, session_factory=application.state.session_factory,
                                      client=object(), generator=generator, normalizer=fake_normalizer)
    done = client.get(f"/v1/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "COMPLETED", done.get("error")
    assert calls == [("wan21_vace_1_3b", "city skyline at night", b"\x89PNG\r\n\x1a\nframe", "image/png")]
    with application.state.session_factory() as session:
        artifact = session.get(MediaArtifact, UUID(done["artifacts"][0]["id"]))
        metadata = artifact.metadata_json
    assert metadata["provider"] == "generative" and metadata["generated"] is True and metadata["license"] == "Apache-2.0"
    assert metadata["license_acknowledged"] is True and metadata["generative_provider"] == "wan21_vace_1_3b"
    from workers.ai_editor.asset_agents import BrollAgent

    BrollAgent().validate(metadata)  # placeable as manual B-roll like any verified asset

    def unavailable(*_a, **_k):
        raise GenerativeUnavailable("MODEL_NOT_INSTALLED")

    second = client.post(f"/v1/clips/{clip_id}/generative-assets", headers=auth | {"Idempotency-Key": "gen-job-2"}, json=body).json()
    job_module.process_generative_job(second["id"], generative_settings, session_factory=application.state.session_factory,
                                      client=object(), generator=unavailable, normalizer=fake_normalizer)
    failed = client.get(f"/v1/jobs/{second['id']}", headers=auth).json()
    assert failed["status"] == "FAILED" and failed["error"]["code"] == "MODEL_NOT_INSTALLED"
