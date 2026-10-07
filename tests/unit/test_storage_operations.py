"""Synthetic files only: accounting, cleanup constraints and offline recovery."""

import json
import os
import time
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend.core.errors import DomainError
from backend.models import JobStep, ProcessingJob, Project, User, Video
from scripts import cleanup_local
from storage import LocalStorageProvider
from storage.inventory import local_inventory
from storage.maintenance import apply_plan, create_plan, fingerprint


def attempt(storage, name="old.wav", *, age=10):
    directory = storage.attempt_directory(str(uuid4()), str(uuid4()), str(uuid4()))
    path = directory / name
    path.write_bytes(b"synthetic temporary audio")
    timestamp = time.time() - age * 86_400
    os.utime(path, (timestamp, timestamp))
    return path


def test_usage_is_authenticated_owned_and_does_not_expose_names_paths(
    client, auth, project_id, application, settings, mp4_header
):
    response = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("private-name.mp4", mp4_header, "video/mp4")},
        data={"authorized": "true"},
    )
    assert response.status_code == 201
    with application.state.session_factory.begin() as session:
        foreign = User(id=uuid4(), local_code="synthetic-foreign")
        project = Project(id=uuid4(), user_id=foreign.id, title="must-not-appear")
        session.add(foreign)
        session.flush()
        session.add(project)
        session.flush()
        session.add(
            Video(
                project_id=project.id,
                storage_key="foreign.mp4",
                checksum="a" * 64,
                bytes=9000,
                mime_type="video/mp4",
                original_name="secret",
                status="READY",
            )
        )
    assert client.get("/v1/storage/usage").status_code == 401
    result = client.get("/v1/storage/usage", headers=auth)
    assert result.status_code == 200
    value = result.json()
    assert value["registered_bytes"] == len(mp4_header)
    assert value["projects"][0]["sources_bytes"] == len(mp4_header)
    assert value["projects"][0]["objects"] == 1
    assert value["local"]["bytes"] == len(mp4_header)
    assert "private-name" not in result.text and "must-not-appear" not in result.text
    assert str(settings.storage_root) not in result.text


def test_inventory_reports_partial_results_and_separates_temporary_files(tmp_path):
    storage = LocalStorageProvider(tmp_path / "media")
    attempt(storage)
    (storage.root / "published.mp4").write_bytes(b"synthetic published")
    full = local_inventory(storage.root)
    assert full["files"] == 2 and full["temporary_files"] == 1
    assert full["temporary_bytes"] < full["bytes"]
    assert full["complete"] and full["disk_free_bytes"] > 0
    limited = local_inventory(storage.root, max_entries=1)
    assert not limited["complete"] and limited["bytes"] <= full["bytes"]


def test_inventory_and_cleanup_never_follow_links(tmp_path, application):
    storage = LocalStorageProvider(tmp_path / "media")
    outside = tmp_path / "private-outside"
    outside.mkdir()
    (outside / "private.mp4").write_bytes(b"private synthetic")
    link = storage.root / "attempts"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires Windows developer mode")
    inventory = local_inventory(storage.root)
    assert inventory["bytes"] == 0 and not inventory["complete"]
    with pytest.raises(DomainError, match="CLEANUP_UNSAFE_ENTRY"):
        create_plan(storage, application.state.session_factory)
    assert (outside / "private.mp4").is_file()


def test_cleanup_removes_only_old_unreferenced_attempts_preserving_sources_and_cache(
    application, settings
):
    storage = application.state.storage
    old = attempt(storage)
    recent = attempt(storage, "recent.wav", age=1)
    source = storage.root / "sources" / "original.mp4"
    source.parent.mkdir()
    source.write_bytes(b"synthetic source")
    published = storage.root / "a" / "published.mp4"
    published.parent.mkdir()
    published.write_bytes(b"synthetic prior revision")
    for path in (source, published):
        os.utime(path, (time.time() - 30 * 86_400,) * 2)
    plan = create_plan(storage, application.state.session_factory)
    assert [row["key"] for row in plan["files"]] == [old.relative_to(storage.root).as_posix()]
    with pytest.raises(DomainError, match="MAINTENANCE_OFFLINE_REQUIRED"):
        apply_plan(storage, application.state.session_factory, plan, fingerprint(plan))
    result = apply_plan(
        storage, application.state.session_factory, plan, fingerprint(plan), writers_paused=True
    )
    assert result["removed_files"] == 1 and not old.exists()
    assert recent.exists() and source.exists() and published.exists()


def test_new_or_modified_candidate_invalidates_whole_plan(application):
    storage = application.state.storage
    first, second = attempt(storage), attempt(storage, "second.wav")
    plan = create_plan(storage, application.state.session_factory)
    second.write_bytes(b"changed synthetic bytes")
    with pytest.raises(DomainError, match="CLEANUP_PLAN_CHANGED"):
        apply_plan(
            storage, application.state.session_factory, plan, fingerprint(plan), writers_paused=True
        )
    assert first.exists() and second.exists()


def test_references_and_active_jobs_block_cleanup(
    client, auth, project_id, mp4_header, application
):
    storage = application.state.storage
    path = attempt(storage)
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("fixture.mp4", mp4_header, "video/mp4")},
        data={"authorized": "true"},
    ).json()
    job = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers={**auth, "Idempotency-Key": "storage-fixture"},
        json={"video_id": video["id"]},
    ).json()
    with pytest.raises(DomainError, match="MAINTENANCE_BUSY"):
        create_plan(storage, application.state.session_factory)
    with application.state.session_factory.begin() as session:
        row = session.scalar(select(ProcessingJob))
        row.status = "COMPLETED"
        step = session.scalar(select(JobStep))
        step.checkpoint = {"prepared": {"path": str(path)}}
    assert create_plan(storage, application.state.session_factory)["files"] == []
    assert path.exists() and job["id"]


@pytest.mark.parametrize("days", [0, 1, 6, 366, True])
def test_retention_cannot_be_reduced_or_forged(application, days):
    with pytest.raises(DomainError, match="CLEANUP_INVALID_RETENTION"):
        create_plan(
            application.state.storage, application.state.session_factory, minimum_age_days=days
        )


def test_tampered_plan_cannot_target_published_files(application):
    storage = application.state.storage
    attempt(storage)
    plan = create_plan(storage, application.state.session_factory)
    plan["files"][0]["key"] = "sources/original.mp4"
    with pytest.raises(DomainError, match="CLEANUP_PLAN_CHANGED"):
        apply_plan(
            storage, application.state.session_factory, plan, fingerprint(plan), writers_paused=True
        )


def test_cli_resumes_only_previously_running_services_when_helper_fails(monkeypatch):
    class FakeStack:
        project = "fixture"
        stopped = False
        calls = []

        def sql(self, sql):
            return "0"

        def services(self):
            return [] if self.stopped else ["api", "worker", "postgres"]

        def run(self, args, **kwargs):
            self.calls.append(args)
            if args[0] == "stop":
                self.stopped = True

    stack = FakeStack()

    def fail(*args, **kwargs):
        raise cleanup_local.BackupError("Fixture failure")

    monkeypatch.setattr(cleanup_local, "run_helper", fail)
    with pytest.raises(cleanup_local.BackupError, match="Fixture failure"):
        cleanup_local.apply_offline(stack, {"project": "fixture", "plan": {}, "sha256": "a" * 64})
    assert stack.calls[-1] == ["start", "api", "worker"]
    assert "postgres" not in stack.calls[0]


def test_cli_rejects_wrong_installation_before_pausing_anything():
    class FakeStack:
        project = "expected"

        def sql(self, *args):
            pytest.fail("Wrong installation must be rejected first")

    with pytest.raises(cleanup_local.BackupError, match="outra instalação"):
        cleanup_local.apply_offline(FakeStack(), {"project": "other"})


def test_cli_cancellation_never_pauses_services_or_deletes_files(tmp_path, monkeypatch, capsys):
    (tmp_path / ".env").write_text("# fictitious configuration", encoding="utf-8")
    backup = tmp_path / "backups"
    backup.mkdir()
    plan = {"files": [], "bytes": 0}
    document = {"project": "fixture", "plan": plan, "sha256": fingerprint(plan)}
    (backup / "fixture.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(cleanup_local, "ROOT", tmp_path)
    monkeypatch.setattr(cleanup_local, "find_docker", lambda: "fixture-docker")
    monkeypatch.setattr(cleanup_local, "Stack", lambda *args: None)
    monkeypatch.setattr(cleanup_local.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        cleanup_local.sys,
        "argv",
        ["cleanup", "--apply", "--plan", "backups/fixture.json", "--project-name", "fixture"],
    )
    monkeypatch.setattr("builtins.input", lambda prompt: "")

    def unexpected(*args):
        pytest.fail("Cancel must not contact services")

    monkeypatch.setattr(cleanup_local, "apply_offline", unexpected)
    assert cleanup_local.main() == 0
    assert "nenhum arquivo foi removido" in capsys.readouterr().out
