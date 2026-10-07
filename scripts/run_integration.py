"""Run marked tests only inside this project's already-started Compose stack."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name", default="ai-video-clip-studio-phase1-tests")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument(
        "--marker", choices=("real_media", "postgres", "queue"), default="real_media"
    )
    args = parser.parse_args()
    if not args.project_name.startswith("ai-video-clip-studio-"):
        parser.error("Use um nome isolado com prefixo ai-video-clip-studio-.")
    if not shutil.which("docker"):
        print(
            "Docker indisponível. Nenhum serviço foi iniciado e nenhum teste de integração foi executado."
        )
        return 2
    project_root = Path(__file__).resolve().parents[1]
    env_file = args.env_file or project_root / ".env"
    if not env_file.is_file():
        print("Configuração privada ausente; execute scripts/setup_local.py primeiro.")
        return 2
    forwarded_environment = ["-e", "STUDIO_TEST_COMPOSE=1"]
    if args.marker == "postgres":
        test_url = os.environ.get("STUDIO_TEST_DATABASE_URL", "")
        parsed = urlsplit(test_url)
        if (
            parsed.scheme != "postgresql+psycopg"
            or parsed.hostname != "postgres"
            or not parsed.path.lstrip("/").startswith("studio_test_")
        ):
            print(
                "Defina STUDIO_TEST_DATABASE_URL para banco descartável studio_test_* no Postgres deste projeto."
            )
            return 2
        forwarded_environment.extend(["-e", "STUDIO_TEST_DATABASE_URL"])
    elif args.marker == "queue":
        test_url = os.environ.get("STUDIO_TEST_REDIS_URL", "")
        parsed = urlsplit(test_url)
        database_index = parsed.path.lstrip("/")
        if (
            parsed.scheme not in {"redis", "rediss"}
            or parsed.hostname != "redis"
            or not database_index.isdigit()
            or not 1 <= int(database_index) <= 15
        ):
            print("Defina STUDIO_TEST_REDIS_URL para índice de testes 1–15 no Redis deste projeto.")
            return 2
        postgres_url = urlsplit(os.environ.get("STUDIO_TEST_DATABASE_URL", ""))
        if (
            postgres_url.scheme != "postgresql+psycopg"
            or postgres_url.hostname != "postgres"
            or not postgres_url.path.lstrip("/").startswith("studio_test_")
        ):
            print("Defina também STUDIO_TEST_DATABASE_URL para banco descartável studio_test_*.")
            return 2
        forwarded_environment.extend(
            ["-e", "STUDIO_TEST_DATABASE_URL", "-e", "STUDIO_TEST_REDIS_URL"]
        )
    command = [
        "docker",
        "compose",
        "--project-name",
        args.project_name,
        "--env-file",
        str(env_file),
        "--file",
        str(project_root / "docker-compose.yml"),
        "exec",
        "-T",
        *forwarded_environment,
        "api",
        "python",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-m",
        args.marker,
    ]
    # Docker executes only this explicitly named project's API container.
    # Test output can include application data; do not echo it automatically.
    try:
        result = subprocess.run(
            command, cwd=project_root, capture_output=True, check=False, timeout=300
        )
    except subprocess.TimeoutExpired:
        print(
            "Tempo limite atingido; saída privada não exibida. Confira o processo de testes no projeto isolado."
        )
        return 1
    if result.returncode == 0:
        summary = re.search(r"\b(\d+) passed\b", result.stdout.decode("utf-8", errors="replace"))
        if not summary or int(summary.group(1)) == 0:
            print(
                "Nenhum teste aprovado comprovado; seleção vazia ou testes pulados não contam como validação."
            )
            return 3
        print(f"{summary.group(1)} teste(s) aprovado(s) no projeto isolado.")
    else:
        print(
            f"Testes não concluídos com sucesso (código {result.returncode}); nenhum log privado foi exibido."
        )
        print(
            "Para diagnóstico, execute o comando pytest no container do projeto usando apenas fixtures sintéticas."
        )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
