import hmac
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

import yaml
from dotenv import dotenv_values

from backend.core.settings import Settings
from scripts.setup_local import create_local_env, main


def _private_check(condition: bool, message: str) -> None:
    # Avoid pytest's assertion rewriting showing generated credentials on failure.
    if not condition:
        raise AssertionError(message)


def test_generated_env_parses_settings_without_exposing_credentials(tmp_path, monkeypatch, capsys):
    for name in tuple(os.environ):
        if name.startswith("STUDIO_"):
            monkeypatch.delenv(name)
    destination = tmp_path / ".env"
    assert create_local_env(destination)
    values = dotenv_values(destination)
    configured = Settings(_env_file=destination)
    database_url = urlsplit(configured.database_url.get_secret_value())
    redis_url = urlsplit(configured.redis_url.get_secret_value())
    _private_check(database_url.scheme == "postgresql+psycopg", "Unexpected database driver")
    _private_check(database_url.hostname == "postgres", "Unexpected database host")
    _private_check(
        hmac.compare_digest(unquote(database_url.password), values["STUDIO_POSTGRES_PASSWORD"]),
        "Database credentials do not match",
    )
    _private_check(redis_url.hostname == "redis", "Unexpected Redis host")
    _private_check(
        hmac.compare_digest(unquote(redis_url.password), values["STUDIO_REDIS_PASSWORD"]),
        "Redis credentials do not match",
    )
    _private_check(
        hmac.compare_digest(
            configured.local_api_token.get_secret_value(), values["STUDIO_LOCAL_API_TOKEN"]
        ),
        "Token was not parsed correctly",
    )
    assert configured.allowed_hosts == ["localhost", "127.0.0.1", "api"]
    assert configured.allowed_origins == [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    assert configured.storage_root == Path("/var/lib/studio/media")
    assert configured.local_user_id == UUID(values["STUDIO_LOCAL_USER_ID"])
    assert not configured.test_mode
    assert capsys.readouterr().out == ""


def test_setup_never_changes_existing_private_configuration(tmp_path, monkeypatch, capsys):
    destination = tmp_path / ".env"
    original = b"# fictitious fixture only\nSTUDIO_LOCAL_API_TOKEN=fixture-never-used\n"
    destination.write_bytes(original)
    monkeypatch.setattr(sys, "argv", ["setup_local.py", "--output", str(destination)])
    assert main() == 0
    assert destination.read_bytes() == original
    output = capsys.readouterr().out
    assert "preservada" in output
    assert "fixture-never-used" not in output


def test_each_installation_generates_distinct_private_values(tmp_path, monkeypatch, capsys):
    first, second = tmp_path / "first.env", tmp_path / "second.env"
    assert create_local_env(first)
    monkeypatch.setattr(sys, "argv", ["setup_local.py", "--output", str(second)])
    assert main() == 0
    first_values, second_values = dotenv_values(first), dotenv_values(second)
    secret_names = (
        "STUDIO_POSTGRES_PASSWORD",
        "STUDIO_REDIS_PASSWORD",
        "STUDIO_LOCAL_API_TOKEN",
        "STUDIO_SESSION_SECRET",
    )
    output = capsys.readouterr().out
    for name in secret_names:
        _private_check(len(first_values[name]) >= 32, "Generated credential is too short")
        _private_check(
            not hmac.compare_digest(first_values[name], second_values[name]),
            "Two installations shared a generated credential",
        )
        _private_check(second_values[name] not in output, "Setup output exposed a credential")
    assert first_values["STUDIO_LOCAL_USER_ID"] != second_values["STUDIO_LOCAL_USER_ID"]


def test_compose_keeps_broker_data_and_rejects_eviction_without_publishing_databases():
    root = Path(__file__).resolve().parents[2]
    document = yaml.safe_load((root / "docker-compose.yml").read_text(encoding="utf-8"))
    services = document["services"]
    redis = services["redis"]
    command = "\n".join(redis["command"])
    assert "appendonly yes" in command
    assert "appendfsync everysec" in command
    assert "maxmemory-policy noeviction" in command
    assert "maxmemory 192mb" in command
    assert "requirepass %s" in command
    assert "$$STUDIO_REDIS_PASSWORD" in command
    assert redis["user"] == "redis"
    assert "studio_redis:/data" in redis["volumes"]
    assert "studio_redis" in document["volumes"]
    assert "ports" not in redis
    assert "ports" not in services["postgres"]
    assert "ports" not in services["api"]
    assert services["api"]["environment"]["TMPDIR"] == "/var/lib/studio/uploads"
    assert "studio_upload_tmp:/var/lib/studio/uploads" in services["api"]["volumes"]
    assert "studio_upload_tmp" in document["volumes"]
    assert "ports" not in services["web"]
    assert services["gateway"]["ports"] == ["127.0.0.1:3000:8080", "127.0.0.1:8000:8081"]
    assert services["gateway"]["networks"] == ["studio_access", "studio_private"]
    for name in ("api", "web", "worker", "postgres", "redis"):
        assert services[name]["networks"] == ["studio_private"]
    assert document["networks"]["studio_private"]["internal"] is True
