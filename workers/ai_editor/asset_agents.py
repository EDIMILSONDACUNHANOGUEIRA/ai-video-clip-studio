"""Owned local resources first; private transcripts never become external queries."""

import re
import unicodedata
from uuid import UUID

from backend.models import MusicAsset
from backend.schemas.assets import PUBLIC_TOPICS, AssetSuggestion
from backend.schemas.editing import EditingContext
from workers.rendering.media import MediaError


class BrollAgent:
    kind = "video"
    cues = {
        "data_center": {"servidor", "servidores", "datacenter", "datacenters"},
        "artificial_intelligence": {"llama", "chatgpt", "inteligencia", "artificial"},
        "technology": {"computador", "computadores", "software", "python", "sql"},
        "education": {"aula", "aulas", "ensino", "aprendizado"},
        "nature": {"floresta", "florestas", "natureza", "arvore"},
        "gaming": {"gameplay", "jogo", "jogos"},
        "business": {"negocio", "empresa", "escritorio"},
    }

    def suggest(self, context):
        context = EditingContext.model_validate(context.model_dump())
        suggestions = []
        for index, segment in enumerate(context.segments):
            a, b = max(context.start_us, segment.start_us), min(context.end_us, segment.end_us)
            if a >= b:
                continue
            text = (
                unicodedata.normalize("NFKD", segment.text.casefold())
                .encode("ascii", "ignore")
                .decode()
            )
            tokens = set(re.findall(r"[a-z]+", text))
            for topic, markers in self.cues.items():
                if tokens.intersection(markers):
                    suggestions.append(
                        AssetSuggestion(
                            topic=topic,
                            query=PUBLIC_TOPICS[topic],
                            segment_index=index,
                            start_us=a,
                            end_us=b,
                        ).model_dump(mode="json")
                    )
                    break
            if len(suggestions) == 4:
                break
        return {
            "method": "local_lexical_context",
            "suggestions": suggestions,
            "external_requests": 0,
            "automatic_placement": False,
        }

    def validate(self, metadata):
        if (
            metadata.get("kind") != self.kind
            or metadata.get("authorization_declared") is not True
            or metadata.get("normalization") != "asset-normalization-v1"
        ):
            raise ValueError("Asset evidence mismatch")
        if metadata.get("provider") == "local" and metadata.get("license") == "owned":
            return
        # Generated locally on the user's request, after the model licence was acknowledged.
        if (metadata.get("provider") == "generative" and metadata.get("generated") is True
                and metadata.get("license_acknowledged") is True and isinstance(metadata.get("license"), str)):
            return
        if metadata.get("provider") != "pexels" or metadata.get("license") != "Pexels":
            raise ValueError("Asset license not eligible")


class ImageAgent(BrollAgent):
    kind = "image"


class SoundEffectAgent:
    def resolve(self, library, asset_id, checksum=None):
        # The existing library verifies bytes and license and gives local WAVs priority.
        return library.resolve(asset_id, checksum) if library else None


class MusicAgent:
    def choose(self, document, project_id, sessions, profile, *, enabled=False, replace=False):
        """One owned choice per new plan; saved/manual selections retain priority.

        ``replace`` is an explicit request for a different owned track.
        """
        from sqlalchemy import select

        from workers.ai_editor.music_selection import select_owned_music

        if not enabled:
            return document, {"code": "MUSIC_AUTOMATIC_DISABLED", "external_requests": 0}
        current = document.get("music_asset_id")
        if current and not replace:
            return document, {"code": "MUSIC_EXISTING_SELECTION_PRESERVED", "external_requests": 0}
        with sessions() as session:
            candidates = [
                {
                    "id": str(asset.id),
                    "project_id": str(asset.project_id),
                    "status": asset.status,
                    "duration_us": asset.duration_us,
                    "checksum": asset.checksum,
                    "metadata": asset.media_metadata,
                }
                for asset in session.scalars(
                    select(MusicAsset)
                    .where(MusicAsset.project_id == project_id, MusicAsset.status == "READY")
                    .order_by(MusicAsset.id)
                    .limit(20)
                )
            ]
        if replace:
            candidates = [c for c in candidates if c["id"] != str(current)]
        report = select_owned_music(candidates, project_id=project_id, category=profile.category)
        selected = report["selected"]
        if selected is None:
            return document, report
        return {
            **document,
            "music_asset_id": selected["asset_id"],
            "music_volume": profile.music_volume,
            "music_offset_us": 0,
            "music_ducking": True,
            "__ai_music": selected,
        }, report

    def resolve(self, document, project_id, sessions, verified_path):
        if not document.get("music_asset_id"):
            return None
        try:
            identifier = UUID(document["music_asset_id"])
            owner = UUID(str(project_id))
        except (ValueError, TypeError, AttributeError):
            raise MediaError("MUSIC_INVALID", "Referência de música inválida.") from None
        with sessions() as session:
            asset = session.get(MusicAsset, identifier)
            if (
                not asset
                or asset.project_id != owner
                or asset.status != "READY"
                or not isinstance(asset.media_metadata, dict)
                or asset.media_metadata.get("authorization_declared") is not True
                or asset.media_metadata.get("upload_complete") is False
                or not isinstance(asset.checksum, str)
                or not re.fullmatch(r"[a-f0-9]{64}", asset.checksum)
            ):
                raise MediaError("MUSIC_INVALID", "Música autorizada indisponível neste projeto.")
            key, checksum = asset.storage_key, asset.checksum
            expected = document.get("__ai_music")
            if "__ai_music" in document and (
                not isinstance(expected, dict)
                or set(expected) != {"asset_id", "sha256"}
                or expected["asset_id"] != str(asset.id)
                or expected["sha256"] != checksum
            ):
                raise MediaError("MUSIC_CHANGED", "A música escolhida mudou desde o plano salvo.")
        return {
            "path": verified_path(key, checksum),
            "volume": document.get("music_volume", 0.15),
            "offset_us": document.get("music_offset_us", 0),
            "ducking": document.get("music_ducking", True),
        }
