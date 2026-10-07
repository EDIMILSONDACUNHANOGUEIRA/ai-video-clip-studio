"""Resolve owned cached assets and translate explicit source placements to output."""

import wave
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from backend.models import MediaArtifact
from backend.schemas.editing import OwnedVisualAsset, VisualPlacement
from workers.ai_editor.asset_agents import BrollAgent, ImageAgent
from workers.ai_editor.autonomy import lexical_visual_evidence
from workers.ai_editor.compiler import _project
from workers.ai_editor.sounds import LocalSound, LocalSoundLibrary
from workers.rendering.media import MediaError


@dataclass(frozen=True)
class VisualCue:
    path: Path
    checksum: str
    start_us: int
    end_us: int
    provenance: dict


def owned_asset(identifier, project_id, sessions, verified_path):
    with sessions() as session:
        row = session.get(MediaArtifact, UUID(identifier))
        if (
            not row
            or row.project_id != project_id
            or row.kind != "EXTERNAL_ASSET"
            or row.metadata_json.get("authorization_declared") is not True
        ):
            raise MediaError("AI_ASSET_INVALID", "Recurso autorizado indisponível neste projeto.")
        path = verified_path(row.storage_key, row.checksum)
        return (
            path,
            row.checksum,
            {**row.metadata_json, "artifact_id": str(row.id), "sha256": row.checksum},
        )


class ProjectSoundLibrary(LocalSoundLibrary):
    def __init__(self, root, selected, project_id, sessions, verified_path):
        super().__init__(root)
        self.selected = {}
        for identifier in selected:
            path, checksum, metadata = owned_asset(identifier, project_id, sessions, verified_path)
            if metadata.get("kind") != "sound" or metadata.get("topic") not in {
                "soft_impact",
                "click",
                "whoosh",
            }:
                raise ValueError("Not a sound asset")
            if metadata.get("normalization") != "asset-normalization-v1" or metadata.get(
                "license"
            ) not in {
                "CC0-1.0",
                "CC-BY-3.0",
                "CC-BY-4.0",
                "Account terms confirmed by administrator",
                "owned",
            }:
                raise ValueError("Sound provenance is not eligible")
            if metadata["topic"] in self.selected:
                raise ValueError("Duplicate sound topic")
            with wave.open(str(path), "rb") as stream:
                duration = stream.getnframes() * 1_000_000 // stream.getframerate()
                if (
                    stream.getcomptype() != "NONE"
                    or stream.getnchannels() != 1
                    or stream.getsampwidth() != 2
                    or stream.getframerate() != 48000
                    or not 10_000 <= duration <= 2_000_000
                ):
                    raise ValueError("Invalid normalized sound")
            self.selected[metadata["topic"]] = LocalSound(
                path,
                checksum,
                duration,
                {
                    **metadata,
                    "asset_id": metadata["topic"],
                },
            )

    def resolve(self, asset_id, expected_checksum=None):
        # Local approved WAVs have priority; replay also fixes the previous checksum.
        local = super().resolve(asset_id, expected_checksum)
        if local:
            return local
        sound = self.selected.get(asset_id)
        return (
            sound
            if sound and (expected_checksum is None or sound.checksum == expected_checksum)
            else None
        )


def own_visual_catalog(context, project_id, sessions, *, semantic_indexer=None, verified_path=None):
    """Only current-project normalized owned resources with matching curated topics."""
    evidence = lexical_visual_evidence(context)
    if not evidence:
        return ()
    catalog, candidates = [], []
    semantic = semantic_indexer is not None and callable(verified_path)
    with sessions() as session:
        rows = session.scalars(
            select(MediaArtifact)
            .where(MediaArtifact.project_id == project_id, MediaArtifact.kind == "EXTERNAL_ASSET")
            .order_by(MediaArtifact.id)
            .limit(256)
        )
        for row in rows:
            metadata = row.metadata_json
            indices = sorted(index for topic, index in evidence if topic == metadata.get("topic"))
            if (
                row.project_id != project_id
                or row.kind != "EXTERNAL_ASSET"
                or metadata.get("provider") != "local"
                or metadata.get("license") != "owned"
                or metadata.get("authorization_declared") is not True
                or metadata.get("normalization") != "asset-normalization-v1"
                or metadata.get("kind") not in {"image", "video"}
                or not indices
            ):
                continue
            try:
                asset = OwnedVisualAsset(
                    artifact_id=str(row.id),
                    sha256=row.checksum,
                    kind=metadata["kind"],
                    topic=metadata["topic"],
                    duration_us=metadata["duration_us"],
                    eligible_segment_indices=indices,
                )
            except (ValueError, KeyError, TypeError):
                continue
            catalog.append(asset)
            if semantic:
                candidates.append((asset, row.storage_key))
            if len(catalog) == (32 if semantic else 4):
                break
    if semantic:
        return semantic_indexer.rank_catalog(candidates, context, verified_path)
    return tuple(catalog)


def compile_visuals(
    placements, compiled, context, project_id, sessions, verified_path, *, expected_assets=None
):
    cues, previous_end, total = [], -1, 0
    for value in sorted(placements, key=lambda p: p["start_us"]):
        placement = VisualPlacement.model_validate(value)
        if not context.start_us <= placement.start_us < placement.end_us <= context.end_us:
            raise ValueError("Visual outside clip")
        if placement.start_us < previous_end:
            raise ValueError("Overlapping visuals")
        projected = _project(compiled.edl, placement.start_us, placement.end_us)
        if (
            len(projected) != 1
            or projected[0][1] - projected[0][0] != placement.end_us - placement.start_us
        ):
            raise ValueError("Visual overlaps removed pause")
        path, checksum, metadata = owned_asset(
            placement.artifact_id, project_id, sessions, verified_path
        )
        if expected_assets is not None and placement.artifact_id in expected_assets:
            expected = expected_assets[placement.artifact_id]
            if (
                checksum != expected["sha256"]
                or metadata.get("provider") != "local"
                or metadata.get("license") != "owned"
                or any(
                    metadata.get(key) != expected[key] for key in ("kind", "topic", "duration_us")
                )
            ):
                raise ValueError("Automatic visual no longer matches owned catalog snapshot")
        if metadata.get("kind") not in {"video", "image"}:
            raise ValueError("Not a normalized visual")
        (BrollAgent() if metadata["kind"] == "video" else ImageAgent()).validate(metadata)
        if placement.end_us - placement.start_us > metadata["duration_us"] + 35_000:
            raise ValueError("Visual too short")
        start, end = projected[0]
        cues.append(VisualCue(path, checksum, start, end, metadata))
        total += end - start
        previous_end = placement.end_us
    if total > compiled.edl["output_duration_us"] // 4:
        raise ValueError("Visuals may occupy at most a quarter of the clip")
    return tuple(cues)
