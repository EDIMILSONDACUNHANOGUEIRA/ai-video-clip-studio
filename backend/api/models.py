"""Model manager (docs/MODELS.md): catalog, what the ``models`` worker sees on disk, and confirmed
install / verify / uninstall / cache jobs. The API never touches model files itself."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Response

from backend.api.security import admin_user
from backend.core.errors import DomainError
from backend.schemas.models import ModelCacheCleanup, ModelInstall, ModelUninstall
from workers.model_manager import state
from workers.model_manager.catalog import CACHE_AREAS, FREE_SPACE_MARGIN_BYTES, IDENTIFIER, catalog
from workers.model_manager.inventory import entry_state
from workers.model_manager.jobs import uninstall_plan

TASK = "studio.models.run"
GIB = 1024**3
FEATURE_LABELS = {
    "transcription": "Transcrição", "openclip": "Busca visual", "mediapipe": "Rosto e pose",
    "segmentation": "Recorte (SAM 2)", "upscale": "Melhoria de resolução", "interpolation": "Câmera lenta",
    "voice_enhancement": "Limpeza de voz", "speaker_analysis": "Separação de falantes", "ai_director": "Diretor IA",
}
MESSAGES = {
    "MODEL_UNKNOWN": ("Modelo desconhecido.", 404),
    "MODEL_MANAGER_OFFLINE": ("O gerenciador de modelos está desligado. Inicie o Studio novamente.", 503),
    "MODEL_JOB_ACTIVE": ("Aguarde a tarefa de modelos em andamento terminar.", 409),
    "MODEL_NOT_INSTALLABLE": ("Este modelo não é instalado pelo Studio; veja a observação.", 409),
    "MODEL_ALREADY_INSTALLED": ("O modelo já está instalado.", 409),
    "MODEL_DAMAGED": ("Há arquivos diferentes do esperado. Verifique ou desinstale antes.", 409),
    "MODEL_DISK_FULL": ("Espaço livre insuficiente no disco dos modelos.", 409),
    "MODEL_REQUIRED": ("Este modelo é necessário para a transcrição e não pode ser removido.", 409),
    "MODEL_IN_USE": ("Um recurso ligado usa este modelo. Desligue o recurso antes de remover.", 409),
    "MODEL_USAGE_UNKNOWN": ("Não foi possível confirmar se o modelo está em uso. Inicie o worker e tente de novo.", 409),
    "MODEL_NOT_INSTALLED": ("O modelo não está instalado.", 409),
    "MODEL_MANAGED_EXTERNALLY": ("Este modelo é gerenciado fora do Studio.", 409),
    "MODEL_PLAN_CHANGED": ("Os arquivos mudaram. Gere uma nova prévia.", 409),
    "MODEL_CONFIRMATION_MISMATCH": ("Digite o identificador do modelo para confirmar.", 422),
    "MODEL_JOB_UNKNOWN": ("Tarefa de modelos desconhecida.", 404),
    "MODEL_QUEUE_UNAVAILABLE": ("Não foi possível enviar a tarefa. Tente novamente.", 503),
}


def _fail(code: str):
    message, status = MESSAGES[code]
    raise DomainError(code, message, status)


def _job_view(job: dict | None) -> dict | None:
    if not job:
        return None
    keys = ("id", "action", "model_id", "status", "bytes_done", "bytes_total", "error_code", "result",
            "created_at", "started_at", "finished_at")
    return {key: job.get(key) for key in keys}


def register_model_routes(app, settings, *, redis_factory=None, sender=None, worker_report=None, gpu_reader=None):
    if worker_report is None:
        from backend.services.hardware import read_worker_report

        def worker_report():
            return read_worker_report(settings)
    if gpu_reader is None:
        from workers.gpu.client import gpu_status

        def gpu_reader():
            return gpu_status(settings) if settings.gpu_offload_enabled else None

    def send(job_id: str):
        nonlocal sender
        if sender is None:
            from workers.queue import make_task_sender

            sender = make_task_sender(settings)
        sender(TASK, {"job_id": job_id}, expires_seconds=state.QUEUE_EXPIRY_SECONDS)

    def facts():
        inventory = state.read_inventory(settings, redis_factory=redis_factory)
        report = worker_report()
        enabled = None if report is None else {row.get("id") for row in report.get("features", [])
                                               if isinstance(row, dict) and row.get("enabled")}
        gpu = gpu_reader() or {}
        vram = (gpu.get("device") or {}).get("vram_total_bytes") or (
            ((report or {}).get("hardware") or {}).get("cuda") or {}).get("vram_total_bytes")
        providers = set(settings.generative_providers) if settings.generative_enabled else set()
        return inventory, enabled, vram, providers

    def in_use(entry, enabled, providers):
        if entry.providers:
            return [f"Gerador {provider}" for provider in entry.providers if provider in providers]
        if enabled is None:
            return None
        return [FEATURE_LABELS.get(feature, feature) for feature in entry.features if feature in enabled]

    def lookup(model_id: str):
        entry = catalog().get(model_id) if IDENTIFIER.fullmatch(model_id or "") else None
        if entry is None:
            _fail("MODEL_UNKNOWN")
        return entry

    def actions(entry, current, inventory, uses, active):
        def gate(*checks):
            for failed, code in checks:
                if failed:
                    return {"allowed": False, "reason": code}
            return {"allowed": True, "reason": None}

        offline, busy = inventory is None, active is not None
        status = current["status"]
        free = ((inventory or {}).get("root") or {}).get("free_bytes")
        managed = entry.managed_by == "studio"
        return {
            "install": gate((not managed or not entry.installable, "MODEL_NOT_INSTALLABLE"), (offline, "MODEL_MANAGER_OFFLINE"),
                            (busy, "MODEL_JOB_ACTIVE"), (status == "installed", "MODEL_ALREADY_INSTALLED"),
                            (status == "damaged", "MODEL_DAMAGED"),
                            (free is not None and free < current["missing_bytes"] + FREE_SPACE_MARGIN_BYTES, "MODEL_DISK_FULL")),
            "uninstall": gate((not managed, "MODEL_MANAGED_EXTERNALLY"), (offline, "MODEL_MANAGER_OFFLINE"),
                              (busy, "MODEL_JOB_ACTIVE"), (entry.required, "MODEL_REQUIRED"),
                              (status in {"not_installed", "unavailable"}, "MODEL_NOT_INSTALLED"),
                              (uses is None, "MODEL_USAGE_UNKNOWN"), (bool(uses), "MODEL_IN_USE")),
            "verify": gate((not managed or not entry.files, "MODEL_MANAGED_EXTERNALLY"), (offline, "MODEL_MANAGER_OFFLINE"),
                           (busy, "MODEL_JOB_ACTIVE"), (status in {"not_installed", "unavailable"}, "MODEL_NOT_INSTALLED")),
        }

    def row(entry, inventory, enabled, vram, providers, last_used, active):
        if inventory is not None and entry.files:
            current = entry_state(entry, inventory)
        else:
            current = {"status": "unavailable" if not entry.files else "unknown", "installed_bytes": 0,
                       "missing_bytes": entry.size_bytes, "verified": False, "damaged_files": [], "location": None}
        uses = in_use(entry, enabled, providers)
        gpu_bound = entry.runs_on in {"gpu", "comfy", "cpu_gpu"} and entry.vram_gb
        return {
            "id": entry.id, "title": entry.title, "family": entry.family, "purpose": entry.purpose,
            "status": current["status"], "installed": current["status"] == "installed",
            "size_bytes": entry.size_bytes, "installed_bytes": current["installed_bytes"],
            "missing_bytes": current["missing_bytes"], "verified": current["verified"],
            "damaged_files": current["damaged_files"], "location": current["location"],
            "runs_on": entry.runs_on, "vram_gb": entry.vram_gb, "ram_gb": entry.ram_gb,
            "fits_vram": (None if not gpu_bound or not vram else vram >= entry.vram_gb * GIB * 0.95),
            "last_used_at": last_used.get(entry.id), "license": entry.license, "license_url": entry.license_url,
            "commercial_use": entry.commercial_use, "note": entry.note, "required": entry.required,
            "managed_by": entry.managed_by, "in_use_by": uses or [],
            "actions": actions(entry, current, inventory, uses, active),
        }

    def ollama_rows(entry, inventory, last_used):
        models = (inventory or {}).get("ollama") or []
        base = {"family": entry.family, "purpose": entry.purpose, "runs_on": "ollama", "vram_gb": None,
                "ram_gb": entry.ram_gb, "fits_vram": None, "license": entry.license, "license_url": entry.license_url,
                "commercial_use": entry.commercial_use, "note": entry.note, "required": False, "managed_by": "ollama",
                "verified": False, "damaged_files": [], "missing_bytes": 0, "in_use_by": [],
                "actions": {name: {"allowed": False, "reason": "MODEL_MANAGED_EXTERNALLY"}
                            for name in ("install", "uninstall", "verify")}}
        if not models:
            return [{**base, "id": entry.id, "title": entry.title,
                     "status": "unknown" if inventory is None else "not_installed", "installed": False,
                     "size_bytes": 0, "installed_bytes": 0, "location": None, "last_used_at": last_used.get(entry.id)}]
        return [{**base, "id": f"{entry.id}:{model['name']}", "title": f"{model['name']} (Ollama)",
                 "status": "installed", "installed": True, "size_bytes": model["bytes"], "installed_bytes": model["bytes"],
                 "location": "ollama", "last_used_at": last_used.get(f"ollama:{model['name']}")}
                for model in models[:16]]

    def current_job():
        try:
            with state.redis_client(settings, redis_factory) as client:
                return state.active_job(client)
        except Exception:  # noqa: BLE001 - shown as "no job" while the broker is unreachable
            return None

    @app.get("/v1/models")
    def models(response: Response, owner: UUID = Depends(admin_user)):
        response.headers["Cache-Control"] = "no-store"
        inventory, enabled, vram, providers = facts()
        last_used = state.read_last_used(settings, redis_factory=redis_factory)
        active = current_job()
        rows = []
        for entry in catalog().values():
            if entry.managed_by == "ollama":
                rows.extend(ollama_rows(entry, inventory, last_used))
            else:
                rows.append(row(entry, inventory, enabled, vram, providers, last_used, active))
        cache = (inventory or {}).get("cache") or {}
        titles = {area.id: (area.title, area.note) for area in CACHE_AREAS}
        titles["staging"] = ("Downloads interrompidos", "Sobras de instalações que não terminaram.")
        return {
            "version": "model-manager-v1",
            "manager": {"online": inventory is not None, "observed_at": (inventory or {}).get("observed_at"),
                        **{key: ((inventory or {}).get("root") or {}).get(key)
                           for key in ("free_bytes", "total_bytes", "writable")}},
            "hardware": {"vram_total_bytes": vram},
            "models": rows,
            "cache": [{"id": key, "title": titles[key][0], "note": titles[key][1],
                       "bytes": int((cache.get(key) or {}).get("bytes") or 0),
                       "files": int((cache.get(key) or {}).get("files") or 0)} for key in titles],
            "job": _job_view(active),
        }

    def start(action, model_id, payload=None):
        if state.read_inventory(settings, redis_factory=redis_factory) is None:
            _fail("MODEL_MANAGER_OFFLINE")
        with state.redis_client(settings, redis_factory) as client:
            job = state.create_job(client, action, model_id, payload)
            if job is None:
                _fail("MODEL_JOB_ACTIVE")
            try:
                send(job["id"])
            except Exception:  # noqa: BLE001 - a broker failure must not leave the lock behind
                job.update(status="FAILED", error_code="MODEL_QUEUE_UNAVAILABLE")
                state.save_job(client, job)
                state.release(client, job["id"])
                _fail("MODEL_QUEUE_UNAVAILABLE")
        return _job_view(job)

    def checked(entry, name):
        inventory, enabled, vram, providers = facts()
        details = row(entry, inventory, enabled, vram, providers, {}, current_job())
        decision = details["actions"][name]
        if not decision["allowed"]:
            _fail(decision["reason"])
        return inventory

    @app.post("/v1/models/{model_id}/install", status_code=202)
    def install(model_id: str, body: ModelInstall, owner: UUID = Depends(admin_user)):
        entry = lookup(model_id)
        checked(entry, "install")
        return start("install", entry.id)

    @app.post("/v1/models/{model_id}/verify", status_code=202)
    def verify(model_id: str, owner: UUID = Depends(admin_user)):
        entry = lookup(model_id)
        checked(entry, "verify")
        return start("verify", entry.id)

    @app.post("/v1/models/{model_id}/uninstall-preview")
    def uninstall_preview(model_id: str, owner: UUID = Depends(admin_user)):
        entry = lookup(model_id)
        inventory = checked(entry, "uninstall")
        plan = uninstall_plan(entry, inventory)
        return {"model_id": entry.id, "files": [{"path": row["at"], "bytes": row["bytes"]} for row in plan["remove"]][:64],
                "file_count": len(plan["remove"]), "bytes": plan["bytes"], "freed_bytes": plan["freed_bytes"],
                "kept": plan["kept"][:16], "token": plan["token"]}

    @app.post("/v1/models/{model_id}/uninstall", status_code=202)
    def uninstall(model_id: str, body: ModelUninstall, owner: UUID = Depends(admin_user)):
        entry = lookup(model_id)
        if body.confirm_model_id != entry.id:
            _fail("MODEL_CONFIRMATION_MISMATCH")
        inventory = checked(entry, "uninstall")
        if uninstall_plan(entry, inventory)["token"] != body.token:
            _fail("MODEL_PLAN_CHANGED")
        return start("uninstall", entry.id, {"token": body.token})

    @app.post("/v1/models/cache-cleanup", status_code=202)
    def cache_cleanup(body: ModelCacheCleanup, owner: UUID = Depends(admin_user)):
        return start("clean_cache", None, {"areas": sorted(set(body.areas))})

    @app.get("/v1/models/jobs/{job_id}")
    def job(job_id: UUID, response: Response, owner: UUID = Depends(admin_user)):
        response.headers["Cache-Control"] = "no-store"
        with state.redis_client(settings, redis_factory) as client:
            record = state.read_job(client, str(job_id))
        if record is None:
            _fail("MODEL_JOB_UNKNOWN")
        return _job_view(record)

    @app.post("/v1/models/jobs/{job_id}/cancel", status_code=202)
    def cancel(job_id: UUID, owner: UUID = Depends(admin_user)):
        with state.redis_client(settings, redis_factory) as client:
            record = state.read_job(client, str(job_id))
            if record is None:
                _fail("MODEL_JOB_UNKNOWN")
            if record["status"] == "QUEUED":
                record.update(status="CANCELLED", error_code="MODEL_JOB_CANCELLED")
                state.save_job(client, record)
                state.release(client, record["id"])
            elif record["status"] == "RUNNING":
                state.request_cancel(client, record["id"])
        return _job_view(record)


__all__ = ["register_model_routes"]
