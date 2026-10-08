"""Phase-three local analysis; suggestions never edit the source media."""

from pathlib import Path

from workers.pacing import AudioAnalyzer, PacingEngine
from workers.scene_detection import SceneDetector
from workers.scoring.control import AnalysisError, Budget, positive_duration
from workers.scoring.engine import ClipScoringEngine
from workers.scoring.segmenter import Segmenter
from workers.scoring.selector import ClipSelector


def analyze(
    source_proxy: Path,
    audio: Path | None,
    transcript: dict,
    *,
    duration_us: int,
    preset="auto",
    max_clips=3,
    progress=None,
    cancelled=None,
    timeout_seconds=120.0,
    include_audio_bins=False,
) -> dict:
    duration_us = positive_duration(duration_us)
    budget = Budget.start(timeout_seconds, cancelled)
    if not isinstance(transcript, dict) or not isinstance(transcript.get("timeline", {}), dict):
        raise AnalysisError("INVALID_TRANSCRIPT")

    def report(stage, percent):
        budget.check()
        if progress is not None:
            progress(stage, percent)

    report("SCENES", 0)
    visual = SceneDetector().detect(source_proxy, duration_us=duration_us, budget=budget)
    report("AUDIO", 30)
    offset = transcript.get("timeline", {}).get("source_origin_us", 0)
    audio_result = AudioAnalyzer().analyze(
        audio, duration_us=duration_us, offset_us=offset, budget=budget
    )
    report("SEGMENTING", 50)
    candidates = Segmenter().generate(
        transcript, duration_us=duration_us, preset=preset, budget=budget
    )
    report("SCORING", 65)
    scoring = ClipScoringEngine()
    scored = []
    for candidate in candidates:
        budget.check()
        scored.append(
            scoring.score(
                candidate,
                duration_us=duration_us,
                audio_bins=audio_result["bins"],
                scenes=visual["scenes"],
            )
        )
    report("SELECTING", 85)
    selected = ClipSelector().select(scored, duration_us=duration_us, max_clips=max_clips)
    pacing = PacingEngine().suggest(audio_result, transcript)
    report("ANALYSIS_READY", 99)
    return {
        "schema_version": 1,
        "scenes": visual["scenes"],
        "candidates": selected,
        "pacing": pacing,
        "outcome": "selected"
        if any(item["selected"] for item in selected)
        else "no_eligible_candidates",
        "visual_analysis": {key: value for key, value in visual.items() if key != "scenes"},
        "audio_analysis": {
            key: value for key, value in audio_result.items() if key not in {"bins", "suggestions"}
        },
        "analysis_version": "local-analysis-v1",
        "preset": preset,
        **({"producer_audio_bins": audio_result["bins"]} if include_audio_bins else {}),
    }
