"""PCM measurements; silence is an energy heuristic, not a speech classifier."""

import wave
from pathlib import Path

import numpy as np

from workers.scoring.control import AnalysisError, Budget, finite_number, positive_duration

VERSION = "pcm-energy-v1"


class AudioAnalyzer:
    def __init__(
        self,
        *,
        window_samples=1600,
        silence_rms=0.015,
        saturation_level=0.98,
        min_pause_us=700_000,
        max_duration_us=7_200_000_000,
    ):
        if (
            not isinstance(window_samples, int)
            or isinstance(window_samples, bool)
            or not 160 <= window_samples <= 16000
            or not finite_number(silence_rms)
            or not 0 < silence_rms < 1
            or not finite_number(saturation_level)
            or not 0 < saturation_level <= 1
            or any(
                not isinstance(value, int) or isinstance(value, bool) or value <= 0
                for value in (min_pause_us, max_duration_us)
            )
        ):
            raise AnalysisError("INVALID_AUDIO_CONFIGURATION")
        self.window_samples, self.silence_rms, self.saturation_level = (
            window_samples,
            silence_rms,
            saturation_level,
        )
        self.min_pause_us, self.max_duration_us = min_pause_us, max_duration_us

    def analyze(
        self, path: Path | None, *, duration_us: int, offset_us=0, budget: Budget | None = None
    ) -> dict:
        duration_us = positive_duration(duration_us)
        budget = budget or Budget.start()
        budget.check()
        if not isinstance(offset_us, int) or isinstance(offset_us, bool):
            raise AnalysisError("INVALID_AUDIO_TIMING")
        if duration_us > self.max_duration_us:
            raise AnalysisError("AUDIO_ANALYSIS_LIMIT")
        if path is None:
            return {
                "available": False,
                "bins": [],
                "suggestions": [],
                "version": VERSION,
                "warnings": ["audio_unavailable"],
            }
        bins = []
        try:
            with wave.open(str(path), "rb") as source:
                if (
                    source.getnchannels() != 1
                    or source.getsampwidth() != 2
                    or source.getframerate() != 16000
                    or source.getcomptype() != "NONE"
                ):
                    raise AnalysisError("UNSUPPORTED_ANALYSIS_AUDIO")
                declared = source.getnframes()
                if declared <= 0 or declared * 1_000_000 // 16000 > self.max_duration_us:
                    raise AnalysisError("AUDIO_ANALYSIS_LIMIT")
                cursor = 0
                while True:
                    budget.check()
                    payload = source.readframes(self.window_samples)
                    if not payload:
                        break
                    if len(payload) % 2:
                        raise AnalysisError("INVALID_ANALYSIS_AUDIO")
                    values = np.frombuffer(payload, dtype="<i2").astype(np.float64) / 32768.0
                    window_start = cursor
                    start = max(0, offset_us + cursor * 1_000_000 // 16000)
                    cursor += len(values)
                    end = min(duration_us, offset_us + cursor * 1_000_000 // 16000)
                    if cursor > declared:
                        raise AnalysisError("INVALID_ANALYSIS_AUDIO")
                    if end > start:
                        # Measure only the part that lies on the canonical video
                        # timeline; negative audio origins must not contaminate RMS.
                        first_sample = max(
                            0, ((-offset_us) * 16000 + 999_999) // 1_000_000 - window_start
                        )
                        final_sample = min(
                            len(values),
                            (duration_us - offset_us) * 16000 // 1_000_000 - window_start,
                        )
                        canonical_values = values[first_sample:final_sample]
                        if len(canonical_values) == 0:
                            continue
                        rms = float(np.sqrt(np.mean(canonical_values * canonical_values)))
                        saturated = float(
                            np.mean(np.abs(canonical_values) >= self.saturation_level)
                        )
                        bins.append(
                            {
                                "start_us": start,
                                "end_us": end,
                                "rms": rms,
                                "saturation": saturated,
                                "silence": rms <= self.silence_rms,
                            }
                        )
                if cursor != declared:
                    raise AnalysisError("INVALID_ANALYSIS_AUDIO")
        except (wave.Error, OSError, EOFError) as exc:
            raise AnalysisError("AUDIO_ANALYSIS_FAILED") from exc
        pauses = []
        pending = None
        for item in bins:
            if item["silence"]:
                if pending is None:
                    pending = {"start_us": item["start_us"], "end_us": item["end_us"]}
                else:
                    pending["end_us"] = item["end_us"]
            elif pending is not None:
                if pending["end_us"] - pending["start_us"] >= self.min_pause_us:
                    pauses.append(pending)
                pending = None
        if pending and pending["end_us"] - pending["start_us"] >= self.min_pause_us:
            pauses.append(pending)
        return {
            "available": bool(bins),
            "bins": bins,
            "version": VERSION,
            "suggestions": [
                {
                    **pause,
                    "kind": "LOW_ENERGY_PAUSE",
                    "requires_review": True,
                    "automatic_removal": False,
                }
                for pause in pauses
            ],
            "thresholds": {
                "silence_rms": self.silence_rms,
                "saturation_level": self.saturation_level,
            },
            "warnings": ["energy_silence_is_not_vad"],
        }
