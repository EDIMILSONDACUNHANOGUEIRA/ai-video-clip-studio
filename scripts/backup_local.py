"""Offline local backups and restoration into a fresh, isolated Compose project.

Never removes application containers/volumes, overwrites backups, bundles secrets or prints data.
Its own helper containers are ephemeral and keep no log of the streamed payload.
Only a stack without pending workflows or unacknowledged writers can be backed up.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MEDIA_ROOT = "/var/lib/studio/media"
APPLICATIONS = ("gateway", "web", "download_worker", "io_worker", "ollama", "worker", "api")
# to_jsonb keeps the auto-edit predicate compatible with pre-0005 databases.
# Terminal job status alone does not prove that every attempt stopped writing.
ACTIVE_WORK_SQL = """
SELECT
 (SELECT count(*) FROM processing_jobs AS job
  WHERE job.status NOT IN ('COMPLETED','FAILED')
     OR to_jsonb(job)->>'auto_edit_status' IN ('waiting_generation','queued','editing'))
 +
 (SELECT count(*) FROM job_steps AS step
  WHERE step.status = 'RUNNING'
     OR coalesce(jsonb_array_length(nullif(to_jsonb(step)->'active_tokens', 'null'::jsonb)), 0) > 0)
"""
EXPORT_MEDIA = """
import pathlib, sys, tarfile
root = pathlib.Path('/var/lib/studio/media')
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise RuntimeError('LINK_IN_STORAGE')
        if not path.is_file() and not path.is_dir():
            raise RuntimeError('SPECIAL_FILE_IN_STORAGE')
        archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
"""
IMPORT_MEDIA = """
import hashlib, json, pathlib, shutil, sys, tarfile
root = pathlib.Path('/var/lib/studio/media')
if any(root.iterdir()):
    raise RuntimeError('RESTORE_STORAGE_NOT_EMPTY')
hashes = {}
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
    for item in archive:
        name = pathlib.PurePosixPath(item.name)
        if name.is_absolute() or '..' in name.parts or not name.parts or '\\\\' in item.name:
            raise RuntimeError('UNSAFE_ARCHIVE_PATH')
        if not item.isfile() and not item.isdir():
            raise RuntimeError('UNSAFE_ARCHIVE_ENTRY')
        destination = root.joinpath(*name.parts)
        if item.isdir():
            destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with archive.extractfile(item) as source, destination.open('xb') as output:
                while block := source.read(1024 * 1024):
                    digest.update(block)
                    output.write(block)
            destination.chmod(0o600)
            hashes[item.name] = digest.hexdigest()
print(json.dumps(hashes, sort_keys=True))
"""


class BackupError(RuntimeError):
    pass


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def media_hashes(path: Path) -> dict[str, str]:
    result = {}
    with tarfile.open(path, "r:") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            if name.is_absolute() or ".." in name.parts or not name.parts or "\\" in item.name:
                raise BackupError("Caminho inseguro no arquivo de mídia.")
            if item.isdir():
                continue
            if not item.isfile() or item.name in result:
                raise BackupError("Entrada insegura ou duplicada no arquivo de mídia.")
            with archive.extractfile(item) as stream:
                result[item.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


class Stack:
    def __init__(self, docker: str, project: str, env_file: Path):
        if not re.fullmatch(r"ai-video-clip-studio(?:-[a-z0-9][a-z0-9-]{0,90})?", project):
            raise BackupError("Nome de projeto inválido.")
        if not env_file.is_file():
            raise BackupError("Configuração privada ausente.")
        self.docker, self.project = docker, project
        self.command = [
            docker,
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "--file",
            str(ROOT / "docker-compose.yml"),
        ]

    def run(self, args, *, compose=True, stdin=None, stdout=None, timeout=600):
        result = subprocess.run(
            [*(self.command if compose else [self.docker]), *args],
            cwd=ROOT,
            stdin=stdin,
            stdout=stdout or subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            shell=False,
        )
        if result.returncode:
            raise BackupError("Comando local falhou; saída privada não exibida.")
        return result.stdout

    def services(self):
        return self.run(["ps", "--status", "running", "--services"]).decode().split()

    def sql(self, statement):
        return (
            self.run(
                [
                    "exec",
                    "-T",
                    "postgres",
                    "sh",
                    "-ec",
                    'export PGPASSWORD="$POSTGRES_PASSWORD"; exec psql -X -A -t -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
                    "studio-backup",
                    statement,
                ]
            )
            .decode()
            .strip()
        )

    def media_volume(self):
        volumes = (
            self.run(
                [
                    "volume",
                    "ls",
                    "--filter",
                    f"label=com.docker.compose.project={self.project}",
                    "--filter",
                    "label=com.docker.compose.volume=studio_media",
                    "--format",
                    "{{.Name}}",
                ],
                compose=False,
            )
            .decode()
            .split()
        )
        if len(volumes) != 1:
            raise BackupError("Volume de mídia isolado não encontrado.")
        return volumes[0]

    def database_fingerprint(self):
        tables = self.sql(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
        ).split()
        result = {}
        for table in tables:
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
                raise BackupError("Nome de tabela inesperado.")
            statement = (
                "SELECT json_build_object('count',count(*),'checksum',"
                "md5(coalesce(string_agg(md5(row_to_json(t)::text),'' "
                "ORDER BY md5(row_to_json(t)::text)),''))) "
                f'FROM public."{table}" t'
            )
            result[table] = json.loads(self.sql(statement))
        return result

    def helper(self, image, volume, code, *, readonly=False, stdin=None, stdout=None):
        mount = f"type=volume,source={volume},target={MEDIA_ROOT}" + (
            ",readonly" if readonly else ""
        )
        return self.run(
            [
                "run",
                "--pull=never",
                # The media archive streams through stdout: a json-file log would keep a
                # full second copy of it, and a kept container would keep that log on disk.
                "--rm",
                "--log-driver",
                "none",
                "--name",
                f"{self.project}-backup-{uuid4().hex[:12]}",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--user",
                "10001:10001",
                "-i",
                "--mount",
                mount,
                image,
                "python",
                "-c",
                code,
            ],
            compose=False,
            stdin=stdin,
            stdout=stdout,
        )

    def local_image(self, reference):
        image = (
            self.run(["image", "inspect", reference, "--format", "{{.Id}}"], compose=False)
            .decode()
            .strip()
        )
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise BackupError("Imagem auxiliar local inválida.")
        return image

    def require_backup_space(self, image, volume, parent):
        # Estimate tar headers/padding conservatively without exposing file names.
        code = """
import json, pathlib
root = pathlib.Path('/var/lib/studio/media')
required, count = 10240, 0
for path in root.rglob('*'):
    count += 1
    if count > 200000 or path.is_symlink():
        raise RuntimeError('UNSAFE_OR_EXCESSIVE_STORAGE')
    if path.is_file():
        required += ((path.stat().st_size + 511) // 512) * 512 + 4096
    elif path.is_dir():
        required += 4096
    else:
        raise RuntimeError('SPECIAL_FILE_IN_STORAGE')
print(json.dumps({'required_bytes': required}))
"""
        required = json.loads(self.helper(image, volume, code, readonly=True))["required_bytes"]
        if not isinstance(required, int) or isinstance(required, bool) or required <= 0:
            raise BackupError("Não foi possível estimar o espaço do backup.")
        if shutil.disk_usage(parent).free < required + 1024**3:
            raise BackupError("Espaço insuficiente para backup de mídia e reserva de 1 GiB.")


def backup(stack: Stack, destination: Path, *, helper_image: str | None = None):
    running = stack.services()
    if "postgres" not in running or "api" not in running:
        raise BackupError("PostgreSQL e API devem estar em execução antes do backup.")
    container = stack.run(["ps", "--quiet", "api"]).decode().strip()
    image = (
        stack.run(["inspect", container, "--format", "{{.Image}}"], compose=False).decode().strip()
    )
    # A running container may survive removal of its image from the local catalog.
    # Resolve an explicitly supplied helper before stopping any applications.
    helper_image_id = stack.local_image(helper_image or image)
    volume = stack.media_volume()
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stack.require_backup_space(helper_image_id, volume, destination.parent)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    paused = [name for name in APPLICATIONS if name in running]
    stopped = set()

    def pause(services):
        if services:
            # A failed Compose stop may have stopped only part of the group.
            stopped.update(services)
            stack.run(["stop", *services])

    def require_quiescent_jobs():
        if stack.sql(ACTIVE_WORK_SQL) != "0":
            raise BackupError(
                "Aguarde os jobs, edições automáticas e a confirmação de parada das tentativas; "
                "tente em um novo diretório."
            )

    try:
        entrypoints = [name for name in ("gateway", "web") if name in paused]
        pause(entrypoints)
        require_quiescent_jobs()
        # The sidecar shares the worker namespace; stop it before its host worker.
        pause(["ollama"] if "ollama" in paused else [])
        writers = [
            name for name in ("download_worker", "io_worker", "worker", "api") if name in paused
        ]
        pause(writers)
        # Detect a workflow/tentative writer admitted between the first check and stop.
        require_quiescent_jobs()
        with (destination / "database.dump").open("xb") as stream:
            stack.run(
                [
                    "exec",
                    "-T",
                    "postgres",
                    "sh",
                    "-ec",
                    'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_dump -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-privileges',
                ],
                stdout=stream,
            )
        with (destination / "media.tar").open("xb") as stream:
            stack.helper(helper_image_id, volume, EXPORT_MEDIA, readonly=True, stdout=stream)
        manifest = {
            "format": "studio-backup-v1",
            "source_project": stack.project,
            "api_image_id": image,
            "backup_helper_image_id": helper_image_id,
            "files": {name: digest(destination / name) for name in ("database.dump", "media.tar")},
            "media": media_hashes(destination / "media.tar"),
            "requires_private_env": True,
            "database": stack.database_fingerprint(),
            "jobs": "terminal-only",
            "redis": "not-included-no-active-jobs",
        }
        with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2)
        print(
            f"Backup local concluído; {len(manifest['media'])} objetos verificados. Configuração privada não incluída."
        )
    finally:
        # Sequential commands guarantee worker start precedes its Ollama sidecar.
        # On a rejected preflight, writers were never stopped and are left alone.
        for name in reversed(APPLICATIONS):
            if name in stopped:
                stack.run(["start", name])


def restore(stack: Stack, source: Path):
    if not stack.project.startswith("ai-video-clip-studio-restore-"):
        raise BackupError("Restore exige projeto novo com prefixo ai-video-clip-studio-restore-.")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if (
        manifest.get("format") != "studio-backup-v1"
        or manifest.get("source_project") == stack.project
    ):
        raise BackupError("Formato ou projeto de destino inválido.")
    for name in ("database.dump", "media.tar"):
        if digest(source / name) != manifest["files"][name]:
            raise BackupError("Backup corrompido; nenhum dado foi restaurado.")
    if media_hashes(source / "media.tar") != manifest["media"]:
        raise BackupError("Manifesto de mídia diverge do backup.")
    containers = stack.run(["ps", "--all", "--services"]).decode().split()
    volumes = (
        stack.run(
            [
                "volume",
                "ls",
                "--filter",
                f"label=com.docker.compose.project={stack.project}",
                "--format",
                "{{.Name}}",
            ],
            compose=False,
        )
        .decode()
        .split()
    )
    if containers or volumes:
        raise BackupError("Destino já possui containers ou volumes; use outro projeto novo.")
    image = manifest.get("backup_helper_image_id", manifest["api_image_id"])
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise BackupError("Imagem local inválida no manifesto.")
    stack.run(["image", "inspect", image, "--format", "{{.Id}}"], compose=False)
    stack.run(["up", "-d", "--no-build", "--wait", "postgres"])
    if (
        stack.sql(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'"
        )
        != "0"
    ):
        raise BackupError("Banco de destino não está vazio.")
    volume = f"{stack.project}_studio_media"
    stack.run(
        [
            "volume",
            "create",
            "--label",
            f"com.docker.compose.project={stack.project}",
            "--label",
            "com.docker.compose.volume=studio_media",
            volume,
        ],
        compose=False,
    )
    with (source / "media.tar").open("rb") as stream:
        restored = json.loads(stack.helper(image, volume, IMPORT_MEDIA, stdin=stream))
    if restored != manifest["media"]:
        raise BackupError("Hash da mídia restaurada divergiu; destino preservado para diagnóstico.")
    with (source / "database.dump").open("rb") as stream:
        stack.run(
            [
                "exec",
                "-T",
                "postgres",
                "sh",
                "-ec",
                'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_restore -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error --no-owner --no-privileges',
            ],
            stdin=stream,
        )
    if stack.database_fingerprint() != manifest["database"]:
        raise BackupError(
            "Conteúdo do banco restaurado divergiu; destino preservado para diagnóstico."
        )
    print(
        f"Restore local concluído em projeto novo; {len(restored)} objetos com SHA-256 idêntico. Somente PostgreSQL está em execução."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--docker", default=shutil.which("docker"))
    parser.add_argument(
        "--helper-image", help="Existing local Python image for backup only; never pulled"
    )
    args = parser.parse_args()
    try:
        if not args.docker:
            raise BackupError("Docker não encontrado; informe --docker ou ajuste PATH.")
        stack = Stack(args.docker, args.project_name, args.env_file.resolve())
        if args.action == "backup":
            backup(stack, args.directory.resolve(), helper_image=args.helper_image)
        else:
            if args.helper_image:
                raise BackupError("--helper-image é usado somente ao criar backup.")
            restore(stack, args.directory.resolve())
        return 0
    except BackupError as exc:
        print(f"Operação não concluída: {exc} Nenhum dado foi excluído.")
        return 1
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        # Exceptions can contain DSNs, filesystem names or SQL; never echo them.
        print(
            "Operação não concluída. Verifique destino novo, integridade, ausência de jobs ativos e disponibilidade da stack. Nenhum dado foi excluído."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
