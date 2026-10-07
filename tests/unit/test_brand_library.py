"""Brand kit, owned brand images, asset library and thumbnail text; fictitious data."""

import struct
import zlib
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_editor_controls_api import seeded_clip

from backend.models import MediaArtifact, ProcessingJob
from backend.schemas.advanced_editing import AdvancedEditingOptions
from backend.schemas.brand import BrandKit
from workers.ai_editor.thumbnail_text import ThumbnailTextAgent, clickbait_issues, grounded


def png(width=64, height=32, rgba=(255, 255, 255, 255)):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(rgba) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def upload(client, auth, project_id, key="logo-1", **fields):
    data = {"asset_type": "logo", "license": "owned", "author": "Equipe fictícia",
            "origin": "Criado para o teste", "tags": "marca, logo", "authorized": "true", **fields}
    return client.post(f"/v1/projects/{project_id}/brand-assets", headers=auth | {"Idempotency-Key": key},
                       files={"file": ("logo.png", png(), "image/png")}, data=data)


def test_brand_kit_schema_is_plain_and_maps_caption_style():
    kit = BrandKit(text_color="#ffeeaa", highlight_color="#00FF00", caption_preset="Clean",
                   font="DejaVu Sans Bold", lower_third={"title": "Studio Fictício"})
    style = kit.caption_style({"preset": "Bold", "x": 0.5, "y": 0.82})
    assert style["primary_color"] == "#FFEEAA" and style["preset"] == "Clean" and style["bold"]
    assert style["y"] == 0.82
    for bad in ({"text_color": "red"}, {"name": "<b>x</b>"}, {"font": "Comic Sans"},
                {"lower_third": {"title": "a{\\pos}"}}):
        with pytest.raises(ValidationError):
            BrandKit.model_validate(bad)


def test_brand_assets_need_license_details_and_a_project_video(client, auth, application, project_id):
    assert upload(client, auth, project_id).status_code == 409  # no processed video yet
    seeded_clip(application, project_id)
    assert upload(client, auth, project_id, author="").status_code == 422
    assert upload(client, auth, project_id, license="unknown").status_code == 422
    assert upload(client, auth, project_id, authorized="false").status_code == 422
    first = upload(client, auth, project_id)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["width"] == 64 and body["orientation"] == "landscape"
    assert body["license"] == "owned" and body["tags"] == ["marca", "logo"]
    assert upload(client, auth, project_id).json()["id"] == body["id"]  # idempotent


def test_brand_kit_round_trip_validates_owned_references(client, auth, application, project_id):
    seeded_clip(application, project_id)
    logo = upload(client, auth, project_id).json()["id"]
    url = f"/v1/projects/{project_id}/brand-kit"
    assert client.get(url, headers=auth).json() == {"brand_kit": None}
    kit = {"name": "Marca", "logo_asset_id": logo,
           "watermark": {"asset_id": logo, "position": "bottom_left", "opacity": 0.5, "scale": 0.1}}
    saved = client.put(url, json=kit, headers=auth)
    assert saved.status_code == 200, saved.text
    assert client.get(url, headers=auth).json()["brand_kit"]["watermark"]["position"] == "bottom_left"
    missing = {**kit, "logo_asset_id": "00000000-0000-4000-8000-000000000999"}
    assert client.put(url, json=missing, headers=auth).status_code == 404
    assert client.put(url, json={**kit, "intro_asset_id": logo}, headers=auth).status_code == 422
    assert client.delete(url, headers=auth).status_code == 204
    assert client.get(url, headers=auth).json() == {"brand_kit": None}


def test_asset_library_reports_metadata_and_builtin_resources(client, auth, application, project_id):
    seeded_clip(application, project_id)
    upload(client, auth, project_id)
    with application.state.session_factory.begin() as session:
        job = session.query(ProcessingJob).filter_by(project_id=UUID(project_id)).first()
        session.add(MediaArtifact(
            job_id=job.id, project_id=job.project_id, kind="EXTERNAL_ASSET",
            storage_key="artifacts/x.mp4", checksum="b" * 64, bytes=99, mime_type="video/mp4",
            metadata_json={"kind": "video", "topic": "nature", "provider": "pexels",
                           "license": "Pexels", "author": "Autor", "duration_us": 3_000_000,
                           "width": 1080, "height": 1920, "authorization_declared": True}))
    library = client.get(f"/v1/projects/{project_id}/asset-library", headers=auth).json()
    types = {a["type"] for a in library["assets"]}
    assert {"logo", "video"} <= types and library["missing_license"] == []
    video = next(a for a in library["assets"] if a["type"] == "video")
    assert video["orientation"] == "portrait" and video["tags"] == ["nature"]
    builtin = {b["type"] for b in library["builtin"]}
    assert {"font", "template", "lut"} <= builtin


def test_thumbnail_presets_require_thumbnails():
    with pytest.raises(ValidationError):
        AdvancedEditingOptions(thumbnail_presets=True)
    with pytest.raises(ValidationError):
        AdvancedEditingOptions(thumbnails=True, thumbnail_text={"title": "Oi {\\pos(1,1)}"})
    assert AdvancedEditingOptions(thumbnails=True, thumbnail_presets=True,
                                  thumbnail_text={"title": "Python em dados"}).requested()


def understanding(category="tutorial", phrases=("Como usar Python para analisar dados",)):
    return SimpleNamespace(category=SimpleNamespace(category=category), key_phrases=list(phrases))


class FakeProvider:
    is_local = True

    def __init__(self, answer):
        self.answer = answer

    def generate_structured_output(self, request, *, schema, model, timeout_seconds):
        return schema.model_validate(self.answer)


SPOKEN = "Hoje vamos ver como usar Python para analisar dados de vendas."


def test_thumbnail_text_is_grounded_and_rejects_clickbait():
    assert clickbait_issues("VOCÊ NÃO VAI ACREDITAR!!!") == ["MISLEADING_PHRASE", "ALL_CAPS", "REPEATED_PUNCTUATION"]
    assert grounded("Python para dados", SPOKEN) and not grounded("Ganhe dinheiro rápido", SPOKEN)
    fallback = ThumbnailTextAgent().suggest(understanding(), SPOKEN)
    assert fallback["method"] == "key_phrase" and len(fallback["title"]) <= 40
    assert fallback["cta"] == "Veja o passo a passo"
    bait = ThumbnailTextAgent(FakeProvider({"title": "Segredo chocante revelado"})).suggest(
        understanding(), SPOKEN)
    assert bait["llm_status"] == "rejected" and bait["method"] == "key_phrase"
    good = ThumbnailTextAgent(FakeProvider({"title": "Python para analisar vendas", "cta": "Veja"})).suggest(
        understanding(), SPOKEN)
    assert good["method"] == "local_llm" and good["title"] == "Python para analisar vendas"
    none = ThumbnailTextAgent().suggest(understanding(phrases=()), SPOKEN)
    assert none["title"] is None
