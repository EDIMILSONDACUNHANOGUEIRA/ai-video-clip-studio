"""Generate private Compose configuration once, without printing secrets."""

from __future__ import annotations

import argparse
import json
import os
import secrets
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4


def create_local_env(destination: Path) -> bool:
    """Create a new .env exclusively; preserve every existing file."""
    database_user = "studio"
    database_name = "studio"
    database_password = secrets.token_urlsafe(32)
    redis_password = secrets.token_urlsafe(32)
    values = {
        "STUDIO_POSTGRES_USER": database_user,
        "STUDIO_POSTGRES_DB": database_name,
        "STUDIO_POSTGRES_PASSWORD": database_password,
        "STUDIO_REDIS_PASSWORD": redis_password,
        "STUDIO_DATABASE_URL": (
            f"postgresql+psycopg://{quote(database_user, safe='')}:"
            f"{quote(database_password, safe='')}@postgres:5432/{database_name}"
        ),
        "STUDIO_REDIS_URL": f"redis://:{quote(redis_password, safe='')}@redis:6379/0",
        "STUDIO_LOCAL_API_TOKEN": secrets.token_urlsafe(48),
        "STUDIO_SESSION_SECRET": secrets.token_urlsafe(48),
        "STUDIO_LOCAL_USER_ID": str(uuid4()),
        "STUDIO_STORAGE_ROOT": "/var/lib/studio/media",
        "STUDIO_ALLOWED_HOSTS": json.dumps(["localhost", "127.0.0.1", "api"]),
        "STUDIO_ALLOWED_ORIGINS": json.dumps(
            [
                "http://localhost:8000",
                "http://127.0.0.1:8000",
                "http://localhost:3000",
                "http://127.0.0.1:3000",
            ]
        ),
        "STUDIO_ASR_MODEL_PATH": "/models/tiny",
        "STUDIO_ASR_MODEL_HOST_PATH": "./models-cache/tiny",
        "STUDIO_LLM_PROVIDER": "disabled",
        "STUDIO_FFMPEG_PATH": "/usr/bin/ffmpeg",
        "STUDIO_FFPROBE_PATH": "/usr/bin/ffprobe",
    }
    lines = [
        "# PRIVATE: generated locally; keep outside Git and build context.",
        "# Values target docker-compose.yml, not a host Python process.",
    ]
    for name, value in values.items():
        # Single quotes preserve JSON in Compose dotenv parsing.
        lines.append(
            f"{name}='{value}'" if name.endswith(("HOSTS", "ORIGINS")) else f"{name}={value}"
        )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(destination, flags, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[1] / ".env",
        help="New configuration file; an existing file is never overwritten.",
    )
    args = parser.parse_args()
    try:
        created = create_local_env(args.output)
    except OSError:
        print("Não foi possível criar a configuração; verifique diretório e permissões.")
        return 1
    print(
        "Configuração privada criada. Segredos não foram exibidos."
        if created
        else "Configuração já existente preservada; nenhum valor foi lido ou alterado."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
