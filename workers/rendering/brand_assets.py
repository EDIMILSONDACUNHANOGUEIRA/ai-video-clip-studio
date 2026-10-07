"""Resolve a project's brand kit into verified, workspace-local render inputs."""

from __future__ import annotations

import shutil
from pathlib import Path
from uuid import UUID, uuid4

from backend.models import MediaArtifact
from backend.schemas.brand import BrandKit
from workers.rendering.media import MediaError


def _owned(sessions, identifier, project_id, *, brand_image):
    with sessions() as session:
        row = session.get(MediaArtifact, UUID(identifier))
        valid = row is not None and row.project_id == project_id and (
            row.kind.startswith("BRAND_ASSET_")
            if brand_image
            else row.kind == "EXTERNAL_ASSET" and row.metadata_json.get("kind") == "video"
        )
        if not valid or row.metadata_json.get("authorization_declared") is not True:
            raise MediaError("BRAND_ASSET_UNAVAILABLE", "Um item do kit da marca não está disponível.")
        return row.storage_key, row.checksum, row.mime_type


def prepare_brand(kit, project_id, sessions, verified_path, workspace):
    """Return (BrandKit, renderer branding dict or None)."""
    brand = BrandKit.model_validate(kit)
    branding = {}
    if brand.watermark is not None:
        key, checksum, mime = _owned(sessions, brand.watermark.asset_id, project_id, brand_image=True)
        suffix = ".png" if mime == "image/png" else ".jpg"
        local = Path(workspace) / f"watermark-{uuid4().hex}{suffix}"
        shutil.copyfile(verified_path(key, checksum), local)
        branding["watermark"] = {
            "path": local,
            "position": brand.watermark.position,
            "opacity": float(brand.watermark.opacity),
            "scale": float(brand.watermark.scale),
        }
    if brand.lower_third is not None:
        branding["lower_third"] = {
            "title": brand.lower_third.title,
            "subtitle": brand.lower_third.subtitle,
            "duration_us": int(brand.lower_third.duration_s * 1_000_000),
            "text_color": brand.text_color,
            "accent_color": brand.accent_color,
        }
    return brand, branding or None


def brand_clips(brand, project_id, sessions, verified_path):
    """Verified intro/outro paths (normalized owned videos), or None each."""
    result = []
    for identifier in (brand.intro_asset_id, brand.outro_asset_id):
        if identifier is None:
            result.append(None)
            continue
        key, checksum, _ = _owned(sessions, identifier, project_id, brand_image=False)
        result.append(verified_path(key, checksum))
    return tuple(result)
