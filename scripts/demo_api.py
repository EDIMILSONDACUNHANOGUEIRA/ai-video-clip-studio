"""Exercise the local phase-one API with a user-authorized video."""

from __future__ import annotations

import argparse
import mimetypes
import time
from pathlib import Path
from uuid import uuid4

import httpx
from dotenv import dotenv_values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--authorized", action="store_true", required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--wait-seconds", type=int, default=600)
    args = parser.parse_args()
    if not args.video.is_file() or args.video.suffix.lower() not in {".mp4", ".mov", ".webm"}:
        parser.error("Informe um vídeo MP4, MOV ou WebM existente e autorizado.")
    if not 1 <= args.port <= 65535 or not 1 <= args.wait_seconds <= 7200:
        parser.error("Porta ou prazo de acompanhamento inválido.")
    configuration = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    token = configuration.get("STUDIO_LOCAL_API_TOKEN")
    if not token:
        print("Configuração privada ausente. Execute scripts/setup_local.py primeiro.")
        return 2
    headers = {"Authorization": f"Bearer {token}"}
    mime = {".mov": "video/quicktime", ".webm": "video/webm", ".mp4": "video/mp4"}.get(
        args.video.suffix.lower(), mimetypes.guess_type(args.video.name)[0]
    )
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{args.port}",
            headers=headers,
            timeout=httpx.Timeout(300, connect=5),
            follow_redirects=False,
        ) as client:
            response = client.post("/v1/projects", json={"title": "Demonstração local"})
            response.raise_for_status()
            project_id = response.json()["id"]
            with args.video.open("rb") as source:
                response = client.post(
                    f"/v1/projects/{project_id}/videos",
                    data={"authorized": "true"},
                    files={"file": (args.video.name, source, mime)},
                )
            response.raise_for_status()
            video_id = response.json()["id"]
            response = client.post(
                f"/v1/projects/{project_id}/processing-jobs",
                json={"video_id": video_id},
                headers={"Idempotency-Key": f"demo-{uuid4().hex}"},
            )
            response.raise_for_status()
            job_id = response.json()["id"]
            print(f"Projeto: {project_id}\nJob: {job_id}")
            deadline = time.monotonic() + args.wait_seconds
            previous = None
            while time.monotonic() < deadline:
                response = client.get(f"/v1/jobs/{job_id}")
                response.raise_for_status()
                job = response.json()
                state = job["status"], job["progress"]
                if state != previous:
                    print(f"{state[0]}: {state[1]}% (preparação técnica de mídia)")
                    previous = state
                if job["status"] == "COMPLETED":
                    for artifact in job["artifacts"]:
                        print(f"{artifact['kind']}: {artifact['content_url']} (acesso autenticado)")
                    return 0
                if job["status"] == "FAILED":
                    print(f"Falha: {job['error']['code']}")
                    return 1
                time.sleep(1)
            print("Prazo de acompanhamento encerrado. O job permanece disponível na API.")
            return 3
    except httpx.HTTPStatusError as error:
        # Do not print request/response content, paths, headers or credentials.
        print(f"A API respondeu com HTTP {error.response.status_code}.")
        return 1
    except (httpx.RequestError, OSError):
        print("Não foi possível acessar a API local ou ler o vídeo autorizado.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
