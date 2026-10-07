"""Start the existing local Studio installation without printing private configuration."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def find_docker() -> str | None:
    if found := shutil.which("docker"):
        return found
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        program = os.environ.get("ProgramFiles", "")
        for candidate in (
            Path(local) / "Programs/DockerDesktop/resources/bin/docker.exe",
            Path(program) / "Docker/Docker/resources/bin/docker.exe",
        ):
            if candidate.is_file():
                return str(candidate)
    return None


def enabled(values, name) -> bool:
    return (values.get(name) or "false").lower() in {"1", "true"}


def profile_arguments(values) -> tuple[str, ...]:
    """Optional services from the private .env: local Ollama, the HyperFrames motion worker, the
    CUDA worker and the ComfyUI service with its generative worker."""
    use_ollama = enabled(values, "STUDIO_DIRECTOR_OLLAMA_ENABLED") or values.get("STUDIO_LLM_PROVIDER") == "ollama"
    return (*(("--profile", "llm") if use_ollama else ()),
            *(("--profile", "motion") if enabled(values, "STUDIO_MOTION_ENABLED") else ()),
            *(("--profile", "gpu") if enabled(values, "STUDIO_GPU_OFFLOAD_ENABLED") else ()),
            *(("--profile", "comfy") if enabled(values, "STUDIO_GENERATIVE_ENABLED") else ()))


def choose_project(gateways) -> str | None:
    """The installation to start: the only one found, or the only one whose gateway serves the
    Studio on 127.0.0.1:3000 (other stacks, such as acceptance environments, use other ports)."""
    names = {name for name, _ in gateways}
    if len(names) <= 1:
        return next(iter(names), "ai-video-clip-studio")
    published = {name for name, bindings in gateways
                 if any(binding.get("HostIp") in {"127.0.0.1", ""} and binding.get("HostPort") == "3000"
                        for entries in (bindings or {}).values() for binding in entries or ())}
    return next(iter(published)) if len(published) == 1 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name", help="Existing project; auto-detected when unambiguous.")
    parser.add_argument("--build", action="store_true", help="Build and update this installation.")
    parser.add_argument("--visual-models", type=Path, help="Opt in to the isolated visual worker with a prepared model directory.")
    parser.add_argument("--professional-runtime", type=Path, help="Use a verified private JSON configuration of local professional model bundles.")
    parser.add_argument(
        "--check-only", action="store_true", help="Inspect readiness without starting anything."
    )
    args = parser.parse_args()
    docker = find_docker()
    if not docker:
        print("Docker não encontrado. Instale/configure Docker Desktop Linux antes de iniciar.")
        return 2
    if not (ROOT / ".env").is_file():
        print("Configuração ausente. Execute scripts/setup_local.py e prepare o ASR primeiro.")
        return 2
    values = dotenv_values(ROOT / ".env")
    process_environment = dict(os.environ)
    professional = args.professional_runtime
    saved_professional = ROOT / "config/local-professional.json"
    if professional is None and saved_professional.is_file():
        professional = saved_professional
    if professional:
        sys.path.insert(0, str(ROOT))
        from scripts.professional_runtime import runtime_environment
        try:
            process_environment.update(runtime_environment(professional))
        except (OSError, ValueError, TypeError, KeyError):
            print("Runtime profissional não verificado. Nenhum modelo foi baixado ou alterado.")
            return 2
    visual_models = args.visual_models
    saved_visual = ROOT / "config/local-visual-models.txt"
    if visual_models is None and saved_visual.is_file():
        visual_models = Path(saved_visual.read_text(encoding="utf-8").strip())
    if professional and visual_models is None:
        print("Informe também --visual-models para preparar as dependências CPU dos recursos profissionais.")
        return 2
    if visual_models:
        import hashlib

        sys.path.insert(0, str(ROOT))
        from scripts.prepare_visual_models import MODELS

        directory = visual_models.resolve()
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            if manifest.get("version") != "visual-models-v1" or manifest.get("complete") is not True:
                raise ValueError("Incomplete model manifest")
            for model in MODELS:
                path = directory / model["name"]
                if path.is_symlink() or path.stat().st_size != model["bytes"]:
                    raise ValueError("Model identity mismatch")
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != model["sha256"]:
                    raise ValueError("Model integrity mismatch")
            for variable, model in zip(("OPENCLIP", "MEDIAPIPE_FACE", "MEDIAPIPE_POSE"), MODELS, strict=True):
                process_environment[f"STUDIO_{variable}_MODEL_SHA256"] = model["sha256"]
            process_environment["STUDIO_VISUAL_MODELS_HOST_PATH"] = directory.as_posix()
            process_environment.setdefault("STUDIO_OPENCLIP_ENABLED", "true")
        except (OSError, ValueError, TypeError):
            print("Modelos visuais não verificados. Prepare um diretório novo; nenhum download automático.")
            return 2
    model = Path(values.get("STUDIO_ASR_MODEL_HOST_PATH") or "models-cache/tiny")
    model = model if model.is_absolute() else ROOT / model
    if not (model / "manifest.json").is_file():
        print(
            "Modelo ASR preparado ausente. Consulte docs/ASR_MODEL.md; nenhum download automático."
        )
        return 2

    # The model manager's only writable folder (docs/MODELS.md); ComfyUI mounts its "comfy" part.
    models_root = Path(values.get("STUDIO_MODELS_HOST_PATH") or "models-cache")
    models_root = models_root if models_root.is_absolute() else ROOT / models_root
    if not args.check_only:
        models_root.mkdir(exist_ok=True)
        if enabled(values, "STUDIO_GENERATIVE_ENABLED"):
            (models_root / "comfy").mkdir(exist_ok=True)

    def command(*arguments, timeout=120):
        return subprocess.run(
            [docker, *arguments], cwd=ROOT, env=process_environment, capture_output=True, timeout=timeout, shell=False
        )

    try:
        if command("info", "--format", "{{.ServerVersion}}", timeout=10).returncode:
            if args.check_only or command("desktop", "start", "--detach", timeout=60).returncode:
                print("Docker Engine indisponível. Inicie Docker Desktop e tente novamente.")
                return 2
            deadline = time.monotonic() + 60
            while command("info", "--format", "{{.ServerVersion}}", timeout=5).returncode:
                if time.monotonic() >= deadline:
                    print("Docker ainda não está pronto. Tente novamente após a inicialização.")
                    return 2
                time.sleep(1)
        project = args.project_name
        if not project:
            detected = command(
                "ps",
                "--all",
                "--filter",
                f"label=com.docker.compose.project.working_dir={ROOT}",
                "--filter",
                "label=com.docker.compose.service=gateway",
                "--format",
                '{{.ID}} {{.Label "com.docker.compose.project"}}',
            )
            rows = [line.split() for line in detected.stdout.decode().splitlines() if line.strip()]
            gateways = []
            for identifier, name in rows:
                inspected = command("inspect", "--format", "{{json .HostConfig.PortBindings}}", identifier, timeout=10)
                gateways.append((name, json.loads(inspected.stdout or b"null") if not inspected.returncode else None))
            project = None if detected.returncode else choose_project(gateways)
            if project is None:
                print("Informe --project-name para selecionar a instalação local.")
                return 2
        if not re.fullmatch(r"ai-video-clip-studio(?:-[a-z0-9][a-z0-9-]{0,90})?", project):
            print("Nome de projeto inválido.")
            return 2
        use_ollama = "llm" in profile_arguments(values)
        compose = (
            "compose",
            "--project-name",
            project,
            *(("-f", "docker-compose.yml") if visual_models or professional else ()),
            *(("-f", "docker-compose.vision.yml") if visual_models else ()),
            *(("-f", "docker-compose.professional.yml") if professional else ()),
            *profile_arguments(values),
        )
        if use_ollama and not args.check_only:
            model_cache = Path(
                values.get("STUDIO_OLLAMA_MODELS_HOST_PATH") or "models-cache/ollama"
            )
            model_cache = model_cache if model_cache.is_absolute() else ROOT / model_cache
            image = (
                values.get("STUDIO_OLLAMA_IMAGE")
                or "ollama/ollama:0.35.1@sha256:292ee7945dfc3d5840a181f3ab86fedb1e66703e02c8af98b50f4da56b7e278c"
            )
            if (
                not (model_cache / "manifests").is_dir()
                or command("image", "inspect", image, timeout=10).returncode
            ):
                print(
                    "Ollama habilitado, mas runtime/modelo local não foi preparado. Consulte docs/OLLAMA_LOCAL.md; nenhum download automático."
                )
                return 2
        if command(*compose, "config", "--quiet").returncode:
            print("Configuração Compose inválida; saída privada não exibida.")
            return 2
        if not args.check_only:
            print(
                f"Iniciando {project}; volumes e configuração privada serão preservados.",
                flush=True,
            )
            options = ("--build",) if args.build else ("--no-build", "--no-recreate")
            if command(*compose, "up", "-d", "--wait", *options, timeout=900).returncode:
                print(
                    "Stack não iniciou. Confira Docker Desktop e portas locais; saída privada não exibida."
                )
                return 1
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for url in ("http://127.0.0.1:8000/health/ready", "http://127.0.0.1:3000/"):
            with opener.open(url, timeout=5) as response:
                if response.status != 200:
                    raise OSError("not ready")
        print("Studio disponível: http://127.0.0.1:3000")
        print(
            "API pronta: http://127.0.0.1:8000 — use o token local de .env no formulário de entrada."
        )
        return 0
    except (OSError, subprocess.TimeoutExpired):
        print("Studio não está pronto. Nenhum segredo ou log privado foi exibido.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
