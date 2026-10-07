"""Beat grid and music alignment (opt-in ``beat_sync``).

Speech-safe cuts are never moved to the music. Instead the music start offset
is chosen so that measured beats land on existing edit events (cuts, zooms,
transitions). Only categories where rhythmic editing helps are eligible.
"""

from __future__ import annotations

import math

VERSION = "beat-sync-v1"
BEAT_SYNC_CATEGORIES = frozenset({"gameplay", "vlog", "product"})
TOLERANCE_US = 80_000
MIN_GRID_FIT = 0.6
MAX_EVENTS = 32
MAX_DOWNBEATS = 64


def beat_grid(rhythm: object) -> dict | None:
    """Tempo grid from bounded energy onsets; ``None`` when the pulse is unreliable."""
    if not isinstance(rhythm, dict) or rhythm.get("version") != "energy-onsets-v1":
        return None
    tempo, onsets = rhythm.get("tempo_bpm"), rhythm.get("onsets_us")
    if (
        rhythm.get("status") != "regular_pulse"
        or type(tempo) not in (int, float)
        or not math.isfinite(tempo)
        or not 40 <= tempo <= 240
        or not isinstance(onsets, list)
        or not 6 <= len(onsets) <= 128
        or any(type(o) is not int or o < 0 for o in onsets)
        or onsets != sorted(onsets)
    ):
        return None
    period = round(60_000_000 / tempo)
    angles = [2 * math.pi * (o % period) / period for o in onsets]
    angle = math.atan2(sum(map(math.sin, angles)), sum(map(math.cos, angles)))
    phase = round((angle % (2 * math.pi)) * period / (2 * math.pi)) % period

    def near(o):
        distance = (o - phase) % period
        return min(distance, period - distance) <= TOLERANCE_US

    fit = sum(near(o) for o in onsets) / len(onsets)
    if fit < MIN_GRID_FIT:
        return None
    strength = [0] * 4
    for o in onsets:
        if near(o):
            strength[round((o - phase) / period) % 4] += 1
    downbeat = max(range(4), key=lambda j: (strength[j], -j))
    return {
        "version": "beat-grid-v1",
        "tempo_bpm": round(60_000_000 / period, 2),
        "period_us": period,
        "phase_us": phase,
        "downbeat_index": downbeat,
        "grid_fit": round(fit, 3),
        "sampled_duration_us": rhythm.get("sampled_duration_us", 0),
        "energy_rms": rhythm.get("energy_rms"),
    }


def edit_events(edl: dict, effects: list[dict]) -> list[int]:
    """Output-time instants where the picture changes on purpose."""
    events = {span["output_start_us"] for span in edl["intervals"][1:]}
    for effect in effects:
        if effect["type"] == "zoom":
            events.add(effect["start_us"])
        elif effect["type"] == "transition":
            events.add((effect["start_us"] + effect["end_us"]) // 2)
    return sorted(e for e in events if 0 < e < edl["output_duration_us"])[:MAX_EVENTS]


def plan_beat_sync(
    grid: dict | None,
    events: list[int],
    *,
    category: str,
    output_duration_us: int,
    music_duration_us: int,
) -> dict:
    report = {"version": VERSION, "applied": False, "events": len(events)}
    if category not in BEAT_SYNC_CATEGORIES:
        return report | {"code": "BEAT_SYNC_NOT_APPROPRIATE_FOR_CATEGORY"}
    if grid is None:
        return report | {"code": "MUSIC_PULSE_UNRELIABLE"}
    if not events:
        return report | {"code": "NO_EDIT_EVENTS_TO_SYNC"}
    period, phase = grid["period_us"], grid["phase_us"]
    max_offset = max(0, music_duration_us - output_duration_us)
    first_downbeat = phase + grid["downbeat_index"] * period
    downbeats = [first_downbeat + k * 4 * period for k in range(MAX_DOWNBEATS)]

    def hits(offset):
        aligned = 0
        for event in events:
            distance = (event + offset - phase) % period
            aligned += min(distance, period - distance) <= TOLERANCE_US
        return aligned

    best = None
    for event in events:
        for beat in downbeats:
            offset = beat - event
            if not 0 <= offset <= max_offset:
                continue
            candidate = (hits(offset), -offset, offset, event)
            if best is None or candidate > best:
                best = candidate
    if best is None:
        return report | {"code": "MUSIC_TOO_SHORT_FOR_ALIGNMENT"}
    aligned, _, offset, anchor = best
    extrapolated = offset + output_duration_us > grid["sampled_duration_us"]
    return report | {
        "applied": True,
        "code": "MUSIC_ALIGNED_TO_EDIT_EVENTS",
        "music_offset_us": offset,
        "anchor_event_us": anchor,
        "aligned_events": aligned,
        "tolerance_us": TOLERANCE_US,
        "tempo_bpm": grid["tempo_bpm"],
        "cuts_moved": 0,
        "warnings": ["BEAT_GRID_EXTRAPOLATED_BEYOND_SAMPLE"] if extrapolated else [],
    }
