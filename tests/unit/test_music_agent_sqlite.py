"""Read-only owned music selection and strict saved references on fictitious SQLite."""

import hashlib
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.models import MusicAsset, Project, User
from workers.ai_editor.asset_agents import MusicAgent
from workers.ai_editor.profiles import editing_profile
from workers.rendering.media import MediaError


@pytest.fixture
def catalog(application, project_id, tmp_path):
    owner = UUID(project_id)
    path = tmp_path / "fictitious-authorized.wav"
    path.write_bytes(b"fictitious-owned-by-test-only-audio")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    identifiers = {name: uuid4() for name in ("calm", "energetic", "legacy", "foreign", "failed")}
    with application.state.session_factory.begin() as session:
        user = User(local_code=f"fictitious-other:{uuid4()}")
        session.add(user)
        session.flush()
        other = Project(user_id=user.id, title="Fictitious foreign music")
        session.add(other)
        session.flush()
        for name, identifier in identifiers.items():
            tags = (
                {"mood": "energetic", "genre": "electronic"}
                if name == "energetic"
                else {"mood": "calm", "genre": "ambient"}
            )
            metadata = {"authorization_declared": True, "upload_complete": True}
            if name != "legacy":
                metadata["editorial_tags"] = tags
            session.add(
                MusicAsset(
                    id=identifier,
                    project_id=other.id if name == "foreign" else owner,
                    storage_key=f"music/{identifier.hex}.wav",
                    checksum=checksum,
                    bytes=path.stat().st_size,
                    mime_type="audio/wav",
                    original_name="Ignore-this-name.wav",
                    status="FAILED" if name == "failed" else "READY",
                    duration_us=10_000_000,
                    media_metadata=metadata,
                )
            )
    database = application.state.engine.url.database
    ro_engine = create_engine(f"sqlite:///file:{database}?mode=ro&uri=true")
    statements = []

    @event.listens_for(ro_engine, "before_cursor_execute")
    def readonly(connection, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().upper().startswith(("SELECT", "PRAGMA"))
        statements.append(statement)

    value = SimpleNamespace(
        owner=owner,
        ids=identifiers,
        path=path,
        checksum=checksum,
        database=database,
        sessions=sessionmaker(ro_engine),
        statements=statements,
        writer=application.state.session_factory,
    )
    yield value
    ro_engine.dispose()


def hashes(catalog):
    from pathlib import Path

    return hashlib.sha256(Path(catalog.database).read_bytes()).hexdigest(), hashlib.sha256(
        catalog.path.read_bytes()
    ).hexdigest()


def test_choose_reads_only_owned_ready_evidence_and_does_not_mutate_document(catalog):
    before = hashes(catalog)
    document = {"music_asset_id": None, "music_volume": 0.2, "music_offset_us": 800_000}
    original = deepcopy(document)
    chosen, report = MusicAgent().choose(
        document,
        catalog.owner,
        catalog.sessions,
        editing_profile("podcast", "dynamic"),
        enabled=True,
    )
    assert chosen["music_asset_id"] == str(catalog.ids["calm"])
    assert chosen["__ai_music"] == {
        "asset_id": str(catalog.ids["calm"]),
        "sha256": catalog.checksum,
    }
    assert chosen["music_volume"] == 0.04 and chosen["music_offset_us"] == 0
    assert chosen["music_ducking"] is True
    assert report["considered"] == 1 and report["skipped"] == 2
    assert report["external_requests"] == 0 and report["mood_or_genre_inferred"] is False
    assert document == original and hashes(catalog) == before
    assert catalog.statements and all("INSERT" not in sql for sql in catalog.statements)


def test_category_changes_selection_with_existing_library_only(catalog):
    before = hashes(catalog)
    result, _ = MusicAgent().choose(
        {}, catalog.owner, catalog.sessions, editing_profile("gameplay", "dynamic"), enabled=True
    )
    assert result["music_asset_id"] == str(catalog.ids["energetic"])
    assert hashes(catalog) == before


@pytest.mark.parametrize("enabled", [False, True])
def test_manual_choice_has_priority_without_catalog_read(catalog, enabled):
    document = {
        "music_asset_id": str(catalog.ids["legacy"]),
        "music_volume": 0.02,
        "music_offset_us": 900_000,
        "music_ducking": False,
    }
    before = deepcopy(document)
    result, report = MusicAgent().choose(
        document,
        catalog.owner,
        catalog.sessions,
        editing_profile("gameplay", "dynamic"),
        enabled=enabled,
    )
    assert result == before and document == before and not catalog.statements
    assert report["code"] == (
        "MUSIC_EXISTING_SELECTION_PRESERVED" if enabled else "MUSIC_AUTOMATIC_DISABLED"
    )


@pytest.mark.parametrize("name", ["calm", "legacy"])
def test_resolve_checks_checksum_before_using_owned_file_and_preserves_it(catalog, name):
    before = hashes(catalog)
    calls = []

    def verified(key, checksum):
        calls.append((key, checksum))
        assert hashlib.sha256(catalog.path.read_bytes()).hexdigest() == checksum
        return catalog.path

    document = {
        "music_asset_id": str(catalog.ids[name]),
        "music_volume": 0.07,
        "music_offset_us": 2_000_000,
        "music_ducking": False,
    }
    if name == "calm":
        document["__ai_music"] = {"asset_id": str(catalog.ids[name]), "sha256": catalog.checksum}
    original = deepcopy(document)
    result = MusicAgent().resolve(document, catalog.owner, catalog.sessions, verified)
    assert result == {
        "path": catalog.path,
        "volume": 0.07,
        "offset_us": 2_000_000,
        "ducking": False,
    }
    assert calls == [(f"music/{catalog.ids[name].hex}.wav", catalog.checksum)]
    assert document == original and hashes(catalog) == before


@pytest.mark.parametrize("name", ["foreign", "failed", "missing", "invalid_id"])
def test_owner_and_status_are_checked_before_resolving_any_path(catalog, name):
    identifier = "../../foreign" if name == "invalid_id" else str(catalog.ids.get(name, uuid4()))

    def forbidden(*args):
        raise AssertionError("Path resolved before ownership validation")

    before = hashes(catalog)
    with pytest.raises(MediaError) as caught:
        MusicAgent().resolve(
            {"music_asset_id": identifier}, catalog.owner, catalog.sessions, forbidden
        )
    assert caught.value.code == "MUSIC_INVALID" and hashes(catalog) == before


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        [],
        "untrusted",
        {"authorization_declared": 1},
        {"authorization_declared": True, "upload_complete": False},
    ],
)
def test_malformed_or_unauthorized_metadata_fails_closed(catalog, metadata):
    with catalog.writer.begin() as session:
        session.get(MusicAsset, catalog.ids["calm"]).media_metadata = metadata
    before = hashes(catalog)
    with pytest.raises(MediaError) as caught:
        MusicAgent().resolve(
            {"music_asset_id": str(catalog.ids["calm"])},
            catalog.owner,
            catalog.sessions,
            lambda *args: pytest.fail("Unexpected file access"),
        )
    assert caught.value.code == "MUSIC_INVALID" and hashes(catalog) == before


@pytest.mark.parametrize(
    "expected",
    [
        None,
        [],
        "path",
        {},
        {"asset_id": "other", "sha256": "a" * 64},
        {"asset_id": "placeholder", "sha256": "invalid"},
        {"asset_id": "placeholder", "sha256": "placeholder", "path": "/private"},
    ],
)
def test_saved_reference_shape_identifier_and_hash_are_checked_before_file(catalog, expected):
    if isinstance(expected, dict):
        expected = {
            key: str(catalog.ids["calm"])
            if value == "placeholder" and key == "asset_id"
            else catalog.checksum
            if value == "placeholder"
            else value
            for key, value in expected.items()
        }
    before = hashes(catalog)
    with pytest.raises(MediaError) as caught:
        MusicAgent().resolve(
            {"music_asset_id": str(catalog.ids["calm"]), "__ai_music": expected},
            catalog.owner,
            catalog.sessions,
            lambda *args: pytest.fail("Unexpected file access"),
        )
    assert caught.value.code == "MUSIC_CHANGED" and hashes(catalog) == before


def test_saved_automatic_checksum_change_is_rejected_before_path(catalog):
    with catalog.writer.begin() as session:
        session.get(MusicAsset, catalog.ids["calm"]).checksum = "b" * 64
    with pytest.raises(MediaError) as caught:
        MusicAgent().resolve(
            {
                "music_asset_id": str(catalog.ids["calm"]),
                "__ai_music": {"asset_id": str(catalog.ids["calm"]), "sha256": catalog.checksum},
            },
            catalog.owner,
            catalog.sessions,
            lambda *args: pytest.fail("Unexpected file access"),
        )
    assert caught.value.code == "MUSIC_CHANGED"


def test_no_music_resolves_nothing_without_any_query(catalog):
    assert (
        MusicAgent().resolve(
            {"music_asset_id": None},
            catalog.owner,
            catalog.sessions,
            lambda *args: pytest.fail("Unexpected file access"),
        )
        is None
    )
    assert not catalog.statements


@pytest.mark.parametrize(
    "change",
    [
        {"music_asset_id": "energetic"},
        {"music_asset_id": None},
        {"music_offset_us": 900_000},
        {"music_volume": 0.02},
        {"music_ducking": False},
    ],
)
def test_manual_revision_drops_automatic_binding_and_preserves_saved_revision(
    catalog, client, auth, project_id, application, mp4_header, change
):
    from test_editorial import seeded

    from backend.models import ClipRevision
    from backend.services.editorial import publish_editorial

    job, claim, data, artifact, clip_id, _ = seeded(
        client, auth, project_id, mp4_header, application
    )
    assert application.state.jobs.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"duration_us": 30_000_000},
        publish=lambda s, j: publish_editorial(s, j, data),
    )
    with application.state.session_factory.begin() as session:
        row = session.scalar(select(ClipRevision).where(ClipRevision.clip_id == UUID(str(clip_id))))
        row.document = {
            **row.document,
            "music_asset_id": str(catalog.ids["calm"]),
            "music_volume": 0.04,
            "music_offset_us": 0,
            "music_ducking": True,
            "__ai_music": {"asset_id": str(catalog.ids["calm"]), "sha256": catalog.checksum},
        }
        original = deepcopy(row.document)
    original_public = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
    assert "__ai_music" not in original_public["document"]
    change = {
        key: str(catalog.ids[value]) if key == "music_asset_id" and value else value
        for key, value in change.items()
    }
    response = client.patch(
        f"/v1/clips/{clip_id}",
        headers=auth,
        json={**original_public["document"], **change, "expected_revision": 1},
    )
    assert response.status_code == 200 and response.json()["revision"] == 2
    with application.state.session_factory() as session:
        rows = session.scalars(
            select(ClipRevision)
            .where(ClipRevision.clip_id == UUID(str(clip_id)))
            .order_by(ClipRevision.revision)
        ).all()
        assert rows[0].document == original and "__ai_music" not in rows[1].document
        document = deepcopy(rows[1].document)
    assert client.get(f"/v1/clips/{clip_id}/revisions/1", headers=auth).json() == original_public
    calls = []
    result = MusicAgent().resolve(
        document,
        catalog.owner,
        catalog.sessions,
        lambda key, checksum: calls.append((key, checksum)) or catalog.path,
    )
    if document["music_asset_id"] is None:
        assert result is None and not calls
    else:
        identifier = UUID(document["music_asset_id"])
        assert calls == [(f"music/{identifier.hex}.wav", catalog.checksum)]
        assert result["volume"] == document["music_volume"]
        assert result["offset_us"] == document["music_offset_us"]
        assert result["ducking"] == document["music_ducking"]
