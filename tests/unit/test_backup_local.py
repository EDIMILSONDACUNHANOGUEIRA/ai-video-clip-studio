import io
import json
import os
import shutil
import tarfile

import pytest

from scripts.backup_local import BackupError, Stack, backup, media_hashes, restore


def _archive(path, *, name="sources/example.mp4", kind=tarfile.REGTYPE):
    with tarfile.open(path, "w") as archive:
        item = tarfile.TarInfo(name)
        item.type = kind
        if kind == tarfile.REGTYPE:
            item.size = 3
            archive.addfile(item, io.BytesIO(b"abc"))
        else:
            item.linkname = "outside"
            archive.addfile(item)


def test_backup_manifest_hashes_actual_payload(tmp_path):
    archive = tmp_path / "media.tar"
    _archive(archive)
    assert media_hashes(archive) == {
        "sources/example.mp4": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    }


@pytest.mark.parametrize("name", ["../outside", "/absolute", "directory\\outside"])
def test_backup_rejects_traversal_before_extraction(tmp_path, name):
    archive = tmp_path / "media.tar"
    _archive(archive, name=name)
    with pytest.raises(BackupError):
        media_hashes(archive)


def test_backup_rejects_links(tmp_path):
    archive = tmp_path / "media.tar"
    _archive(archive, kind=tarfile.SYMTYPE)
    with pytest.raises(BackupError):
        media_hashes(archive)


def test_restore_cannot_target_regular_application_project(tmp_path):
    private_env = tmp_path / ".env"
    private_env.write_text("# fictitious configuration", encoding="utf-8")
    stack = Stack("docker", "ai-video-clip-studio", private_env)
    with pytest.raises(BackupError, match="projeto novo"):
        restore(stack, tmp_path / "absent-backup")


def test_missing_helper_image_fails_before_pausing_or_creating_backup(tmp_path):
    class MissingImage:
        def services(self):
            return ["postgres", "api", "web"]

        def run(self, args, **kwargs):
            if args == ["ps", "--quiet", "api"]:
                return b"container-id"
            assert args[0] == "inspect"
            return ("sha256:" + "a" * 64).encode()

        def local_image(self, reference):
            raise BackupError("Imagem removida")

    destination = tmp_path / "new-backup"
    with pytest.raises(BackupError, match="removida"):
        backup(MissingImage(), destination)
    assert not destination.exists()


def test_explicit_helper_is_recorded_without_replacing_source_image(tmp_path):
    import json

    source_id, helper_id = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    class MemoryStack:
        project = "ai-video-clip-studio-test"

        def services(self):
            return ["postgres", "api"]

        def local_image(self, reference):
            assert reference == "existing-local-helper"
            return helper_id

        def media_volume(self):
            return "owned-volume"

        def require_backup_space(self, image, volume, parent):
            assert image == helper_id and volume == "owned-volume" and parent == tmp_path

        def sql(self, statement):
            return "0"

        def database_fingerprint(self):
            return {"fictitious": {"count": 0}}

        def run(self, args, *, stdout=None, **kwargs):
            if args == ["ps", "--quiet", "api"]:
                return b"container-id"
            if args[0] == "inspect":
                return source_id.encode()
            if stdout is not None:
                stdout.write(b"fictitious database dump")
            return b""

        def helper(self, image, volume, code, *, readonly, stdout):
            assert image == helper_id and volume == "owned-volume" and readonly
            with tarfile.open(fileobj=stdout, mode="w|") as archive:
                item = tarfile.TarInfo("sources/fictitious.mp4")
                item.size = 3
                archive.addfile(item, io.BytesIO(b"abc"))

    destination = tmp_path / "new-backup"
    backup(MemoryStack(), destination, helper_image="existing-local-helper")
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["api_image_id"] == source_id
    assert manifest["backup_helper_image_id"] == helper_id
    assert len(manifest["media"]) == 1


def test_insufficient_space_is_rejected_by_read_only_estimate(monkeypatch, tmp_path):
    from collections import namedtuple

    import scripts.backup_local as module

    env = tmp_path / ".env"
    env.write_text("# fixture")
    stack = Stack("docker", "ai-video-clip-studio-test", env)

    def helper(image, volume, code, *, readonly):
        assert readonly and image == "image" and volume == "volume"
        assert "unlink" not in code
        return b'{"required_bytes": 2000000000}'

    monkeypatch.setattr(stack, "helper", helper)
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(
        module.shutil, "disk_usage", lambda _: usage(5_000_000_000, 4_000_000_000, 1_000_000_000)
    )
    with pytest.raises(BackupError, match="Espaço insuficiente"):
        stack.require_backup_space("image", "volume", tmp_path)


class _OperationalStack:
    project = "ai-video-clip-studio-test"

    def __init__(self, *, blockers=("0", "0"), ollama=True, failure=None):
        self.blockers = iter(blockers)
        self.ollama, self.failure = ollama, failure
        self.commands, self.queries = [], []
        self.exports = 0

    def services(self):
        return [
            "postgres",
            "redis",
            "gateway",
            "web",
            "download_worker",
            "io_worker",
            "worker",
            "api",
            *(["ollama"] if self.ollama else []),
        ]

    def local_image(self, _reference):
        return "sha256:" + "a" * 64

    def media_volume(self):
        return "owned-volume"

    def require_backup_space(self, *_args):
        pass

    def sql(self, statement):
        self.queries.append(statement)
        return next(self.blockers)

    def run(self, args, *, stdout=None, **_kwargs):
        self.commands.append(tuple(args))
        if args == ["ps", "--quiet", "api"]:
            return b"container-id"
        if args[0] == "inspect":
            return ("sha256:" + "a" * 64).encode()
        if self.failure == tuple(args):
            raise BackupError("Falha fictícia na pausa")
        if stdout is not None:
            self.exports += 1
            stdout.write(b"fictitious database dump")
        return b""

    def helper(self, _image, _volume, _code, *, readonly, stdout):
        assert readonly
        self.exports += 1
        with tarfile.open(fileobj=stdout, mode="w|") as archive:
            item = tarfile.TarInfo("sources/fictitious.mp4")
            item.size = 3
            archive.addfile(item, io.BytesIO(b"abc"))

    def database_fingerprint(self):
        return {"fictitious": {"count": 0}}


def test_backup_rejected_writer_resumes_only_entrypoints(tmp_path):
    stack = _OperationalStack(blockers=("1",))
    destination = tmp_path / "blocked-writer"
    with pytest.raises(BackupError, match="Aguarde"):
        backup(stack, destination)
    assert stack.exports == 0
    assert not list(destination.iterdir())
    assert [command for command in stack.commands if command[0] in {"stop", "start"}] == [
        ("stop", "gateway", "web"),
        ("start", "web"),
        ("start", "gateway"),
    ]


def test_backup_unknown_writer_state_fails_closed_without_stopping_workers(tmp_path, monkeypatch):
    stack = _OperationalStack()

    def unavailable_sql(_statement):
        raise BackupError("Verificação indisponível")

    monkeypatch.setattr(stack, "sql", unavailable_sql)
    with pytest.raises(BackupError, match="indisponível"):
        backup(stack, tmp_path / "unknown-state")
    assert stack.exports == 0
    assert [command for command in stack.commands if command[0] in {"stop", "start"}] == [
        ("stop", "gateway", "web"),
        ("start", "web"),
        ("start", "gateway"),
    ]


def test_backup_rechecks_writers_before_export_and_restores_start_order(tmp_path):
    stack = _OperationalStack(blockers=("0", "1"))
    destination = tmp_path / "raced-workflow"
    with pytest.raises(BackupError, match="Aguarde"):
        backup(stack, destination)
    assert len(stack.queries) == 2
    assert stack.exports == 0
    stops = [command for command in stack.commands if command[0] == "stop"]
    assert stops == [
        ("stop", "gateway", "web"),
        ("stop", "ollama"),
        ("stop", "download_worker", "io_worker", "worker", "api"),
    ]
    starts = [command for command in stack.commands if command[0] == "start"]
    assert starts == [
        ("start", "api"),
        ("start", "worker"),
        ("start", "ollama"),
        ("start", "io_worker"),
        ("start", "download_worker"),
        ("start", "web"),
        ("start", "gateway"),
    ]


def test_backup_partial_writer_stop_failure_resumes_attempted_services(tmp_path):
    stack = _OperationalStack(
        blockers=("0",), failure=("stop", "download_worker", "io_worker", "worker", "api")
    )
    with pytest.raises(BackupError, match="Falha fictícia"):
        backup(stack, tmp_path / "partial-stop")
    assert stack.exports == 0
    starts = [command for command in stack.commands if command[0] == "start"]
    assert starts[0:3] == [("start", "api"), ("start", "worker"), ("start", "ollama")]
    assert starts[-1] == ("start", "gateway")


@pytest.mark.parametrize("ollama", [True, False])
def test_successful_backup_restarts_only_previously_running_services(tmp_path, ollama):
    stack = _OperationalStack(ollama=ollama)
    destination = tmp_path / "completed-backup"
    backup(stack, destination)
    assert stack.exports == 2
    assert len(stack.queries) == 2
    assert json.loads((destination / "manifest.json").read_text())["jobs"] == "terminal-only"
    starts = [command for command in stack.commands if command[0] == "start"]
    assert (("start", "ollama") in starts) is ollama
    assert ("start", "postgres") not in starts and ("start", "redis") not in starts
    if ollama:
        assert starts.index(("start", "worker")) < starts.index(("start", "ollama"))
    assert starts[-1] == ("start", "gateway")


@pytest.mark.postgres
def test_backup_writer_gate_postgres_readonly_and_legacy_column_compatibility():
    from scripts.backup_local import ACTIVE_WORK_SQL, ROOT

    project = os.environ.get("STUDIO_TEST_BACKUP_COMPOSE_PROJECT")
    if not project:
        pytest.skip("Opt-in local PostgreSQL; only SELECTs over fictitious CTE rows")
    docker = os.environ.get("STUDIO_TEST_BACKUP_DOCKER") or shutil.which("docker")
    if not docker:
        pytest.skip("Local Docker CLI required for read-only SQL verification")
    stack = Stack(docker, project, ROOT / ".env")
    # These rows shadow both real tables: no production row, write or DDL is used.
    statement = f"""
BEGIN READ ONLY;
WITH cases(name, job_status, auto_status, step_status, tokens, expected) AS (VALUES
 ('completed_idle', 'COMPLETED', NULL, 'COMPLETED', '[]'::jsonb, 0),
 ('failed_idle', 'FAILED', NULL, 'FAILED', '[]'::jsonb, 0),
 ('pending', 'PENDING', NULL, 'PENDING', '[]'::jsonb, 1),
 ('auto_waiting', 'COMPLETED', 'waiting_generation', 'COMPLETED', '[]'::jsonb, 1),
 ('auto_queued', 'COMPLETED', 'queued', 'COMPLETED', '[]'::jsonb, 1),
 ('auto_editing', 'COMPLETED', 'editing', 'COMPLETED', '[]'::jsonb, 1),
 ('auto_finished', 'COMPLETED', 'completed', 'COMPLETED', '[]'::jsonb, 0),
 ('terminal_running_step', 'FAILED', NULL, 'RUNNING', '[]'::jsonb, 1),
 ('terminal_active_token', 'COMPLETED', NULL, 'COMPLETED', '["fixture-token"]'::jsonb, 1),
 ('failed_active_token', 'FAILED', NULL, 'FAILED', '["fixture-token"]'::jsonb, 1),
 ('null_tokens', 'COMPLETED', NULL, 'COMPLETED', 'null'::jsonb, 0)
)
SELECT json_agg(json_build_object('name', c.name, 'expected', c.expected, 'actual', (
 WITH processing_jobs(status, auto_edit_status) AS (SELECT c.job_status, c.auto_status),
      job_steps(status, active_tokens) AS (SELECT c.step_status, c.tokens)
 {ACTIVE_WORK_SQL}
))) FROM cases c;
WITH processing_jobs(status) AS (VALUES ('COMPLETED')),
     job_steps(status, active_tokens) AS (VALUES ('COMPLETED', '[]'::jsonb))
{ACTIVE_WORK_SQL};
ROLLBACK;
"""
    lines = stack.sql(statement).splitlines()
    cases = json.loads(next(line for line in lines if line.startswith("[")))
    assert len(cases) == 11
    assert all(case["actual"] == case["expected"] for case in cases), cases
    assert [line for line in lines if line.isdigit()] == ["0"]


def test_helper_containers_are_ephemeral_and_keep_no_payload_log(tmp_path, monkeypatch):
    # The media archive streams through stdout; Docker's json-file log once kept ~50 GB of copies.
    env = tmp_path / ".env"
    env.write_text("# fixture")
    stack = Stack("docker", "ai-video-clip-studio-test", env)
    calls = []
    monkeypatch.setattr(stack, "run", lambda args, **options: calls.append((args, options)) or b"")
    stack.helper("sha256:" + "a" * 64, "owned-volume", "print(1)", readonly=True)
    args, options = calls[0]
    assert args[0] == "run" and options["compose"] is False
    assert "--rm" in args and args[args.index("--log-driver") + 1] == "none"
    assert args.index("--rm") < args.index("sha256:" + "a" * 64)
