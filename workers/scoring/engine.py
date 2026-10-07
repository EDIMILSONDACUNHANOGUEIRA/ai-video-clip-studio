"""Auditable heuristics. Scores do not estimate or promise virality."""

import math
import re
from types import MappingProxyType

from workers.scoring.control import AnalysisError, finite_number, interval, positive_duration

VERSION = "deterministic-clip-score-v1"
DEFAULT_WEIGHTS = MappingProxyType(
    {
        "hook": 0.20,
        "speech": 0.20,
        "audio": 0.15,
        "visual": 0.15,
        "semantic": 0.0,
        "standalone": 0.30,
    }
)


class ClipScoringEngine:
    def __init__(self, weights=None):
        self.weights = dict(DEFAULT_WEIGHTS if weights is None else weights)
        if set(self.weights) != set(DEFAULT_WEIGHTS):
            raise AnalysisError("INVALID_SCORING_WEIGHTS")
        if any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value < 0
            for value in self.weights.values()
        ):
            raise AnalysisError("INVALID_SCORING_WEIGHTS")
        if (
            not math.isclose(sum(self.weights.values()), 1.0, rel_tol=0, abs_tol=1e-6)
            or self.weights["semantic"] != 0
        ):
            raise AnalysisError("INVALID_SCORING_WEIGHTS")

    def score_metrics(self, metrics: dict, reasons=None) -> dict:
        if set(metrics) != set(self.weights):
            raise AnalysisError("INVALID_SCORING_METRICS")
        for value in metrics.values():
            if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or not 0 <= value <= 1
            ):
                raise AnalysisError("INVALID_SCORING_METRICS")
        observed = sum(weight for key, weight in self.weights.items() if metrics[key] is not None)
        score = (
            None
            if observed == 0
            else round(
                100
                * sum(
                    self.weights[key] * value for key, value in metrics.items() if value is not None
                )
                / observed
            )
        )
        return {
            "score": score,
            "coverage": round(observed / sum(self.weights.values()), 6),
            "metrics": dict(metrics),
            "weights": dict(self.weights),
            "version": VERSION,
            "reasons": list(reasons or []),
        }

    @staticmethod
    def audio_metric(candidate: dict, bins: list[dict] | None):
        if not bins:
            return None
        start, end = candidate["start_us"], candidate["end_us"]
        covered = rms_sum = saturation_sum = silence_sum = 0.0
        previous_end = -1
        for item in bins:
            if not isinstance(item, dict):
                raise AnalysisError("INVALID_AUDIO_SIGNAL")
            bs, be = item["start_us"], item["end_us"]
            if (
                not isinstance(bs, int)
                or isinstance(bs, bool)
                or not isinstance(be, int)
                or isinstance(be, bool)
                or bs < 0
                or be <= bs
                or bs < previous_end
            ):
                raise AnalysisError("INVALID_AUDIO_SIGNAL")
            previous_end = be
            for key in ("rms", "saturation"):
                value = item.get(key)
                if not finite_number(value) or not 0 <= value <= 1:
                    raise AnalysisError("INVALID_AUDIO_SIGNAL")
            if not isinstance(item.get("silence"), bool):
                raise AnalysisError("INVALID_AUDIO_SIGNAL")
            overlap = max(0, min(end, be) - max(start, bs))
            if overlap == 0:
                continue
            covered += overlap
            rms_sum += overlap * item["rms"]
            saturation_sum += overlap * item["saturation"]
            silence_sum += overlap * bool(item["silence"])
        if covered < 0.90 * (end - start):
            return None
        energy_presence = min(1.0, rms_sum / covered / 0.05)
        clipping_penalty = min(1.0, saturation_sum / covered * 10)
        return (0.6 * (1 - silence_sum / covered) + 0.4 * energy_presence) * (
            1 - 0.8 * clipping_penalty
        )

    @staticmethod
    def visual_metric(candidate: dict, scenes: list[dict] | None):
        if not scenes:
            return None
        start, end = candidate["start_us"], candidate["end_us"]
        covered = cuts = 0
        previous_end = -1
        for scene in scenes:
            if not isinstance(scene, dict):
                raise AnalysisError("INVALID_VISUAL_SIGNAL")
            ss, se = scene["start_us"], scene["end_us"]
            if (
                not isinstance(ss, int)
                or isinstance(ss, bool)
                or not isinstance(se, int)
                or isinstance(se, bool)
                or ss < 0
                or se <= ss
                or ss < previous_end
            ):
                raise AnalysisError("INVALID_VISUAL_SIGNAL")
            previous_end = se
            change = scene.get("change_score", 0.0)
            if not finite_number(change) or not 0 <= change <= 1:
                raise AnalysisError("INVALID_VISUAL_SIGNAL")
            covered += max(0, min(end, se) - max(start, ss))
            cuts += int(start < ss < end)
        if covered < 0.90 * (end - start):
            return None
        rate = cuts / ((end - start) / 1_000_000)
        moderate_activity = 0.5 + 0.5 * min(1.0, rate / 0.15)
        excess_penalty = max(0.0, 1 - max(0.0, rate - 0.15) / 0.75)
        return moderate_activity * excess_penalty

    def score(self, candidate: dict, *, duration_us: int, audio_bins=None, scenes=None) -> dict:
        duration_us = positive_duration(duration_us)
        interval(candidate["start_us"], candidate["end_us"], duration_us)
        text = candidate.get("text", "")
        if not isinstance(text, str):
            raise AnalysisError("INVALID_CANDIDATE_TEXT")
        normalized = text.strip().lower()
        opening = " ".join(normalized.split()[:12])
        question = "?" in opening or bool(
            re.match(r"^(como|por que|porque|o que|qual|quem|quando|onde|how|why|what)\b", opening)
        )
        curiosity = bool(
            re.search(r"\b(você sabia|voce sabia|o segredo|sabia que|did you know)\b", opening)
        )
        hook = None if not normalized else 0.9 if question else 0.75 if curiosity else 0.35
        word_count = len(normalized.split())
        seconds = (candidate["end_us"] - candidate["start_us"]) / 1_000_000
        speech = min(1.0, word_count / seconds / 2.5) if word_count else None
        standalone = None
        if normalized:
            standalone = 0.4 * (1.0 if candidate.get("starts_at_boundary") else 0.3) + 0.6 * (
                1.0 if candidate.get("ends_at_boundary") else 0.3
            )
            if re.match(r"^(e|mas|porque|então|entao|isso|ele|ela|and|but|because)\b", normalized):
                standalone = max(0.0, standalone - 0.15)
        metrics = {
            "hook": hook,
            "speech": speech,
            "audio": self.audio_metric(candidate, audio_bins),
            "visual": self.visual_metric(candidate, scenes),
            "semantic": None,
            "standalone": standalone,
        }
        reasons = [
            "Avaliação heurística de fronteiras e densidade de fala; não comprova independência semântica.",
            "Perfil determinístico sem LLM; o score não prevê viralização.",
        ]
        if question:
            reasons.append("A abertura contém um sinal lexical de pergunta (heurística).")
        if curiosity:
            reasons.append("A abertura contém uma expressão de curiosidade (heurística).")
        if metrics["audio"] is None:
            reasons.append("Métrica de áudio indisponível; peso excluído da normalização.")
        else:
            reasons.append(
                "Áudio medido por energia, baixa energia e saturação; não é classificação de fala."
            )
        if metrics["visual"] is None:
            reasons.append("Métrica visual indisponível; peso excluído da normalização.")
        else:
            reasons.append("Atividade visual estimada por mudanças HSV amostradas (heurística).")
        return {**candidate, **self.score_metrics(metrics, reasons), "selected": False}
