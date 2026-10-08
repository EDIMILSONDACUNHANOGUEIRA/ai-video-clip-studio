import hashlib
from typing import get_args

import pytest
from pydantic import ValidationError

from backend.api.brand import BUILTIN_FONTS
from backend.schemas.api import RevisionDocument
from backend.schemas.brand import BrandKit
from backend.schemas.fonts import CaptionFont
from workers.captions.renderer import FONT_HASHES, _FONTS, caption_style


def test_schema_and_bundled_catalog_cover_the_actual_renderable_families():
    assert set(get_args(CaptionFont)) == set(_FONTS)
    assert {font["file"] for font in BUILTIN_FONTS} == set(FONT_HASHES)


@pytest.mark.parametrize("font", get_args(CaptionFont))
def test_manual_font_and_brand_font_reach_the_renderer(font):
    document = RevisionDocument(expected_revision=1, start_us=0, end_us=20_000_000, font_family=font)
    assert document.model_dump()["font_family"] == font
    value = BrandKit(font=font).caption_style({"preset":"Impacto"})
    assert caption_style(value)["font_family"] == font


def test_unselected_font_preserves_legacy_revision_shape_and_invalid_font_is_rejected():
    document = RevisionDocument(expected_revision=1, start_us=0, end_us=20_000_000)
    assert "font_family" not in document.model_dump()
    with pytest.raises(ValidationError):
        RevisionDocument(expected_revision=1, start_us=0, end_us=20_000_000, font_family="../private.ttf")


@pytest.mark.parametrize("font", BUILTIN_FONTS)
def test_browser_receives_the_same_verified_font_bytes(client, auth, font):
    response = client.get("/v1/editor/fonts/" + font["file"].removesuffix(".ttf"), headers=auth)
    assert response.status_code == 200
    assert response.headers["content-type"] == "font/ttf"
    assert hashlib.sha256(response.content).hexdigest() == FONT_HASHES[font["file"]]


def test_font_endpoint_requires_session_and_has_no_arbitrary_file_access(client, auth):
    assert client.get("/v1/editor/fonts/Poppins-Bold").status_code in {401,403}
    assert client.get("/v1/editor/fonts/private", headers=auth).status_code == 404
