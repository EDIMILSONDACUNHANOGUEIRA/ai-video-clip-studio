"""Bounded selection of authorized project music; no inference from filenames."""

import math
import re
from uuid import UUID

from backend.schemas.music_selection import declared_tags

# Original editorial preferences, not genre/mood classifiers or calibrated scores.
PREFERENCES = {
    "podcast": ("calm", "ambient", 75.0, 0.08),
    "interview": ("calm", "ambient", 75.0, 0.08),
    "educational": ("neutral", "instrumental", 90.0, 0.12),
    "tutorial": ("neutral", "instrumental", 90.0, 0.12),
    "technology": ("neutral", "electronic", 95.0, 0.12),
    "product": ("bright", "instrumental", 100.0, 0.14),
    "gameplay": ("energetic", "electronic", 125.0, 0.22),
    "motivational": ("energetic", "cinematic", 110.0, 0.18),
    "vlog": ("bright", "acoustic", 100.0, 0.15),
    "storytelling": ("dramatic", "cinematic", 80.0, 0.10),
    "news": ("neutral", "instrumental", 90.0, 0.10),
}


def _finite(value, minimum, maximum):
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum


def select_owned_music(candidates, *, project_id, category):
    """Receive metadata only; unknown evidence causes omission, never a random pick."""
    owner = str(UUID(str(project_id)))
    preference = PREFERENCES.get(category)
    report = {
        "version": "owned-music-selection-v1",
        "method": "declared_tags_and_measured_sample",
        "external_requests": 0,
        "selected": None,
        "considered": 0,
        "skipped": 0,
        "mood_or_genre_inferred": False,
        "beat_sync_applied": False,
    }
    if preference is None:
        return report | {"code": "MUSIC_CATEGORY_UNKNOWN"}
    if not isinstance(candidates, list) or len(candidates) > 20:
        raise ValueError("Music catalog exceeds project limit")
    target_mood, target_genre, target_tempo, target_energy = preference
    ranked = []
    seen = set()
    for value in candidates:
        try:
            identifier = str(UUID(value["id"]))
            if identifier in seen:
                raise ValueError("Duplicate candidate")
            seen.add(identifier)
            metadata = value["metadata"]
            if (
                str(UUID(value["project_id"])) != owner
                or value["status"] != "READY"
                or not isinstance(metadata, dict)
                or metadata.get("authorization_declared") is not True
                or metadata.get("upload_complete") is not True
                or type(value["duration_us"]) is not int
                or value["duration_us"] < 1_000_000
                or not re.fullmatch(r"[a-f0-9]{64}", value["checksum"])
            ):
                raise ValueError("Ineligible music")
            tags = declared_tags(metadata)
            rhythm = metadata.get("rhythm") or {}
            tempo = rhythm.get("tempo_bpm") if isinstance(rhythm, dict) else None
            regularity = rhythm.get("regularity") if isinstance(rhythm, dict) else None
            tempo_available = (
                isinstance(rhythm, dict)
                and rhythm.get("version") == "energy-onsets-v1"
                and rhythm.get("status") == "regular_pulse"
                and _finite(tempo, 40, 240)
                and _finite(regularity, 0.85, 1)
                and type(rhythm.get("sampled_duration_us")) is int
                and 2_000_000 <= rhythm["sampled_duration_us"] <= 30_000_000
            )
            energy = rhythm.get("energy_rms") if isinstance(rhythm, dict) else None
            if _finite(energy, 0, 1) and energy < 0.001:
                raise ValueError("Measured sample is silent or below useful energy")
            energy_available = (
                isinstance(rhythm, dict)
                and rhythm.get("version") == "energy-onsets-v1"
                and _finite(energy, 0.001, 1)
                and type(rhythm.get("sampled_duration_us")) is int
                and 2_000_000 <= rhythm["sampled_duration_us"] <= 30_000_000
            )
            if not tags and not tempo_available and not energy_available:
                raise ValueError("No editorial evidence")
            # Components are preferences with named provenance, never confidence.
            components = {}
            if "mood" in tags:
                components["declared_mood"] = 0.5 if tags["mood"] == target_mood else 0.0
            if "genre" in tags:
                components["declared_genre"] = 0.2 if tags["genre"] == target_genre else 0.0
            if tempo_available:
                components["sampled_pulse"] = 0.2 * max(0.0, 1.0 - abs(tempo - target_tempo) / 80)
            if energy_available:
                components["sampled_energy"] = 0.1 * max(
                    0.0, 1.0 - abs(energy - target_energy) / 0.3
                )
            if sum(components.values()) <= 0:
                raise ValueError("No compatible editorial preference")
            ranked.append((sum(components.values()), identifier, value["checksum"], components))
        except (ValueError, KeyError, TypeError, AttributeError):
            report["skipped"] += 1
    report["considered"] = len(ranked)
    if not ranked:
        return report | {"code": "MUSIC_NO_ELIGIBLE_EVIDENCE"}
    ranked.sort(key=lambda item: (-item[0], item[1]))
    _, identifier, checksum, components = ranked[0]
    return report | {
        "code": "MUSIC_SELECTED_FROM_OWNED_LIBRARY",
        "selected": {"asset_id": identifier, "sha256": checksum},
        "evidence": sorted(components),
    }
