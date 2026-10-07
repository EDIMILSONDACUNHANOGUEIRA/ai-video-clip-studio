"""Brand lower third: the animated HyperFrames overlay when requested and available, otherwise
the existing FFmpeg/ASS version. Any failure falls back; nothing here can fail a render."""

import shutil
from pathlib import Path
from uuid import uuid4

from workers.engines.router import FFMPEG, HYPERFRAMES, EditingEngineRouter, EngineDecision
from workers.motion.client import MotionClient, MotionUnavailable
from workers.motion.schema import HEIGHT, WIDTH, MotionRequest


def motion_request(lower_third: dict) -> MotionRequest:
    return MotionRequest(
        variables={
            "title": lower_third["title"],
            "subtitle": lower_third.get("subtitle") or "",
            "text_color": lower_third["text_color"],
            "accent_color": lower_third["accent_color"],
        },
        duration_us=lower_third["duration_us"],
    )


def overlay_is_valid(path: Path, probe_json, frame_count: int) -> bool:
    """The stored overlay must still be the transparent 1080x1920 PNG-in-MOV the worker made."""
    try:
        data = probe_json(path)
        streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    except Exception:  # noqa: BLE001
        return False
    return len(streams) == 1 and len(data.get("streams", [])) == 1 and (
        streams[0].get("codec_name") == "png" and streams[0].get("pix_fmt") == "rgba"
        and (streams[0].get("width"), streams[0].get("height")) == (WIDTH, HEIGHT)
        and abs(int(streams[0].get("nb_frames") or frame_count) - frame_count) <= 1
    )


def resolve_lower_third(lower_third: dict, style: str, settings, storage, workspace, *,
                        budget_seconds: float, probe_json, router=None, client=None):
    """(renderer motion entry or None, engine report)."""
    requested = HYPERFRAMES if style == "animated" else FFMPEG
    if requested == FFMPEG:
        return None, EngineDecision("lower_third", FFMPEG, FFMPEG).report()
    request = motion_request(lower_third)
    client = client or MotionClient(settings, storage)
    # A stored overlay was verified by the worker; it stays usable while the worker is offline.
    key, cached = client.cached(request), True
    if key is None:
        cached = False
        decision = (router or EditingEngineRouter(settings)).route("lower_third", requested)
        if decision.engine != HYPERFRAMES:
            return None, decision.report()
        try:
            key = client.overlay(request, timeout=min(settings.motion_wait_seconds, budget_seconds))
        except MotionUnavailable as exc:
            return None, EngineDecision("lower_third", requested, FFMPEG, exc.code).report()
    try:
        local = Path(workspace) / f"lower-third-{uuid4().hex}.mov"
        shutil.copyfile(storage.materialize(key, Path(workspace)), local)
    except Exception:  # noqa: BLE001
        return None, EngineDecision("lower_third", requested, FFMPEG, "MOTION_OVERLAY_MISSING").report()
    if not overlay_is_valid(local, probe_json, request.frame_count):
        return None, EngineDecision("lower_third", requested, FFMPEG, "MOTION_OVERLAY_INVALID").report()
    report = EngineDecision("lower_third", requested, HYPERFRAMES).report()
    return {"path": local, "duration_us": request.duration_us}, {**report, "cached": cached,
                                                                 "template": request.template}
