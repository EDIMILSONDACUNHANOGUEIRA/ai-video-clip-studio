"""Preview and explicitly confirm offline cleanup, preserving all referenced objects."""

import argparse
import hashlib
import hmac
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.backup_local import APPLICATIONS, ROOT, BackupError, Stack
from scripts.start_local import find_docker

PROGRAM = """
import json, sys
from backend.core.settings import Settings
from backend.core.database import make_engine, make_session_factory
from backend.core.errors import DomainError
from storage import create_storage
from storage.maintenance import create_plan, apply_plan, fingerprint
request=json.load(sys.stdin)
settings=Settings()
engine=make_engine(settings.database_url.get_secret_value())
sessions=make_session_factory(engine, settings=settings)
try:
    storage=create_storage(settings)
    if request['action']=='preview':
        plan=create_plan(storage,sessions)
        result={'plan':plan,'sha256':fingerprint(plan)}
    else:
        result=apply_plan(storage,sessions,request['plan'],request['sha256'],writers_paused=True)
    print(json.dumps({'ok':True,'result':result}))
except DomainError as error:
    print(json.dumps({'ok':False,'code':error.code})); sys.exit(1)
except Exception:
    print(json.dumps({'ok':False,'code':'CLEANUP_UNAVAILABLE'})); sys.exit(1)
finally:
    engine.dispose()
"""


def run_helper(stack, payload, *, offline=False):
    arguments = (
        ["run", "--no-deps", "--rm", "-T", "--entrypoint", "python", "api", "-c", PROGRAM]
        if offline
        else ["exec", "-T", "api", "python", "-c", PROGRAM]
    )
    result = subprocess.run(
        [*stack.command, *arguments],
        input=json.dumps(payload).encode(),
        capture_output=True,
        cwd=ROOT,
        timeout=600,
        shell=False,
    )
    try:
        data = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise BackupError("Manutenção indisponível; saída privada não exibida.") from None
    if result.returncode or not data.get("ok"):
        code = data.get("code")
        message = (
            "Há jobs ativos. Aguarde todos terminarem."
            if code == "MAINTENANCE_BUSY"
            else "A prévia mudou ou a operação foi interrompida. Gere uma nova prévia; a limpeza pode ter sido parcial."
        )
        raise BackupError(message)
    return data["result"]


def apply_offline(stack, document):
    if document.get("project") != stack.project:
        raise BackupError("A prévia pertence a outra instalação.")
    if (
        stack.sql("SELECT count(*) FROM processing_jobs WHERE status NOT IN ('COMPLETED','FAILED')")
        != "0"
    ):
        raise BackupError("Há jobs ativos. Aguarde todos terminarem.")
    running = stack.services()
    paused = [name for name in APPLICATIONS if name in running]
    try:
        if paused:
            stack.run(["stop", "--timeout", "120", *paused], timeout=900)
        if any(name in APPLICATIONS for name in stack.services()):
            raise BackupError("Ainda há serviços de escrita ativos. Limpeza recusada.")
        return run_helper(
            stack,
            {"action": "apply", "plan": document["plan"], "sha256": document["sha256"]},
            offline=True,
        )
    finally:
        if paused:
            stack.run(
                ["start", *[name for name in reversed(APPLICATIONS) if name in paused]], timeout=180
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name")
    parser.add_argument("--plan", type=Path, help="Private preview file within ./backups.")
    parser.add_argument("--apply", action="store_true", help="Requires interactive confirmation.")
    args = parser.parse_args()
    docker = find_docker()
    if not docker or not (ROOT / ".env").is_file():
        print("Prepare e inicie o Studio antes de usar a manutenção.")
        return 2
    try:
        project = args.project_name
        if not project:
            detected = subprocess.run(
                [
                    docker,
                    "ps",
                    "--all",
                    "--filter",
                    f"label=com.docker.compose.project.working_dir={ROOT}",
                    "--filter",
                    "label=com.docker.compose.service=gateway",
                    "--format",
                    '{{.Label "com.docker.compose.project"}}',
                ],
                capture_output=True,
                timeout=15,
                shell=False,
            )
            names = set(detected.stdout.decode().split())
            if detected.returncode or len(names) != 1:
                raise BackupError("Informe --project-name para selecionar a instalação existente.")
            project = names.pop()
        stack = Stack(docker, project, ROOT / ".env")
        backup_root = ROOT / "backups"
        if backup_root.is_symlink() or backup_root.is_junction():
            raise BackupError("A pasta backups não pode ser um link ou junction.")
        directory = backup_root.resolve()
        destination = (
            (args.plan if args.plan and args.plan.is_absolute() else ROOT / args.plan)
            if args.plan
            else directory / f"cleanup-plan-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.json"
        )
        destination = destination.resolve()
        if not destination.is_relative_to(directory) or destination.suffix != ".json":
            raise BackupError("Guarde a prévia JSON somente em ./backups, fora do versionamento.")
        if args.apply:
            if not args.plan or not sys.stdin.isatty():
                raise BackupError("Aplicação exige --plan e um terminal interativo para confirmar.")
            if destination.stat().st_size > 16 * 1024 * 1024:
                raise BackupError("Prévia excede o limite permitido.")
            document = json.loads(destination.read_text(encoding="utf-8"))
            digest = document.get("sha256", "")
            plan = document.get("plan")
            if (
                not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or not isinstance(plan, dict)
                or not isinstance(plan.get("files"), list)
                or type(plan.get("bytes")) is not int
                or plan["bytes"] < 0
                or len(plan["files"]) > 50_000
            ):
                raise BackupError("Prévia inválida.")
            actual = hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            if not hmac.compare_digest(actual, digest):
                raise BackupError("A prévia foi alterada. Gere outra antes de aplicar.")
            print(
                f"Prévia: {len(document['plan']['files'])} temporários; {document['plan']['bytes']} bytes. Nenhum objeto publicado é elegível."
            )
            phrase = f"LIMPAR TEMPORARIOS {digest[:12]}"
            if input(f"Digite {phrase} para aplicar e pausar os serviços: ") != phrase:
                print("Operação cancelada; nenhum arquivo foi removido.")
                return 0
            result = apply_offline(stack, document)
            print(
                f"Limpeza concluída: {result['removed_files']} arquivos e {result['removed_bytes']} bytes. Serviços anteriores retomados."
            )
        else:
            if "api" not in stack.services():
                raise BackupError("Inicie o Studio antes de preparar a prévia.")
            result = run_helper(stack, {"action": "preview"})
            document = {"project": project, **result}
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("x", encoding="utf-8") as stream:
                json.dump(document, stream, indent=2)
            print(
                f"Prévia criada: {len(result['plan']['files'])} temporários, {result['plan']['bytes']} bytes elegíveis. Nenhum arquivo foi removido."
            )
            print(f"Arquivo privado: {destination.relative_to(ROOT)}")
            print(
                'Para aplicar, use .\\Limpar-Temporarios.ps1 -Apply -Plan "caminho-da-previa" e confirme no terminal.'
            )
        return 0
    except BackupError as error:
        print(str(error))  # Controlled messages only; Stack never includes command output.
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        print(
            "Manutenção interrompida ou prévia inválida. Confira os jobs e gere outra prévia. A limpeza pode ter sido parcial; serviços iniciados antes da operação foram solicitados novamente. Nenhum segredo foi exibido."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
