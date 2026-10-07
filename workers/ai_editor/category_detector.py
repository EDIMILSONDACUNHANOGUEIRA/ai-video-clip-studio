"""Explainable PT/EN heuristics; confidence is not a calibrated probability."""

import re
import unicodedata
from types import MappingProxyType

from backend.schemas.editing import Category, CategoryDetection, ContentFeatures, EditingContext

KEYWORDS = MappingProxyType(
    {
        "podcast": ("podcast", "episodio", "episode", "conversa", "mesa redonda"),
        "gameplay": ("gameplay", "partida", "boss", "respawn", "jogador", "level", "game"),
        "educational": ("aprender", "conceito", "explicar", "aula", "exemplo", "learn", "lesson"),
        "storytelling": (
            "historia",
            "era uma vez",
            "naquele dia",
            "aconteceu",
            "story",
            "once upon",
        ),
        "motivational": (
            "persista",
            "nao desista",
            "superacao",
            "acredite",
            "never give up",
            "believe",
        ),
        "vlog": ("vlog", "meu dia", "minha rotina", "viagem", "daily routine", "my day"),
        "interview": (
            "entrevista",
            "entrevistado",
            "interview",
            "pergunta",
            "resposta",
            "question",
        ),
        "technology": (
            "tecnologia",
            "python",
            "sql",
            "software",
            "servidor",
            "technology",
            "cloud",
        ),
        "news": ("noticia", "reportagem", "jornal", "breaking news", "news", "reporter"),
        "tutorial": (
            "tutorial",
            "passo a passo",
            "primeiro passo",
            "clique",
            "como fazer",
            "step by step",
        ),
        "product": (
            "produto",
            "product",
            "demonstração",
            "demonstracao",
            "comprar",
            "beneficios",
            "review produto",
        ),
    }
)


def normalized_text(value: str) -> str:
    return " ".join(
        re.findall(
            r"\w+",
            "".join(
                char
                for char in unicodedata.normalize("NFKD", value.casefold())
                if not unicodedata.combining(char)
            ),
        )
    )


def intersects(item, context):
    return item.start_us < context.end_us and item.end_us > context.start_us


def content_features(context: EditingContext) -> ContentFeatures:
    duration = context.end_us - context.start_us
    text = " ".join(item.text for item in context.segments if intersects(item, context))
    changes = [
        item
        for item in context.scenes
        if context.start_us < item.start_us < context.end_us and item.change_score >= 0.45
    ]
    weighted, covered = 0.0, 0
    if context.audio and context.audio.available:
        for item in context.audio.bins:
            overlap = min(context.end_us, item.end_us) - max(context.start_us, item.start_us)
            if overlap > 0:
                weighted += overlap * item.rms
                covered += overlap
    return ContentFeatures(
        duration_us=duration,
        transcript_words_per_second=len(text.split()) * 1_000_000 / duration if text else None,
        scene_changes_per_minute=len(changes) * 60_000_000 / duration if context.scenes else None,
        people_count=context.people_count,
        mean_rms=weighted / covered if covered else None,
    )


class CategoryDetector:
    def detect(self, context: EditingContext, *, manual_category: Category | None = None):
        features = content_features(context)
        missing = [
            name
            for name, absent in (
                ("transcript", features.transcript_words_per_second is None),
                ("scenes", features.scene_changes_per_minute is None),
                ("audio", features.mean_rms is None),
                ("people", features.people_count is None),
            )
            if absent
        ]
        if manual_category is not None:
            if manual_category not in KEYWORDS:
                raise ValueError("Invalid manual category")
            return CategoryDetection(
                category=manual_category,
                confidence=1.0,
                method="manual",
                features=features,
                missing_signals=missing,
                evidence=["Categoria escolhida manualmente pelo usuário."],
            )
        text = (
            " "
            + normalized_text(
                " ".join(item.text for item in context.segments if intersects(item, context))
            )
            + " "
        )
        scores, evidence = {}, {}
        for category, keywords in KEYWORDS.items():
            hits = [word for word in keywords if f" {word} " in text]
            # A category-specific label contributes more than broad context words.
            score = sum(
                3
                if word
                in {
                    category,
                    "podcast",
                    "gameplay",
                    "tutorial",
                    "vlog",
                    "entrevista",
                    "noticia",
                    "reportagem",
                }
                else 1
                for word in hits
            )
            reasons = [f"Termo de contexto: {word}." for word in hits]
            # Measurements only corroborate existing semantics, never identify a genre alone.
            if score:
                if (
                    category in {"podcast", "interview"}
                    and features.people_count is not None
                    and features.people_count >= 2
                ):
                    score += 0.25
                    reasons.append("Contagem de pessoas fornecida pela análise: pelo menos duas.")
                if (
                    category == "gameplay"
                    and features.scene_changes_per_minute is not None
                    and features.scene_changes_per_minute >= 15
                ):
                    score += 0.25
                    reasons.append("Mudanças fortes de cena frequentes no trecho.")
                if (
                    category in {"educational", "tutorial"}
                    and features.transcript_words_per_second is not None
                    and features.transcript_words_per_second >= 1
                ):
                    score += 0.25
                    reasons.append(
                        "Densidade do texto transcrito compatível com explicação contínua."
                    )
                if (
                    category == "gameplay"
                    and features.mean_rms is not None
                    and features.mean_rms >= 0.1
                ):
                    score += 0.15
                    reasons.append("Energia RMS medida corrobora atividade no trecho.")
                if category == "podcast" and features.duration_us >= 60_000_000:
                    score += 0.1
                    reasons.append("Janela de pelo menos um minuto corrobora conversa extensa.")
            scores[category], evidence[category] = score, reasons
        ranked = sorted(scores, key=lambda name: (-scores[name], name))
        top, runner = ranked[:2]
        margin = scores[top] - scores[runner]
        if scores[top] < 2 or margin < 0.5:
            return CategoryDetection(
                category="unknown",
                confidence=0.0,
                method="insufficient_evidence",
                features=features,
                missing_signals=missing,
                evidence=["Sinais semânticos insuficientes ou ambíguos; perfil conservador."],
            )
        confidence = round(
            min(0.9, 0.45 + 0.05 * min(5, len(evidence[top])) + 0.2 * margin / scores[top]), 3
        )
        return CategoryDetection(
            category=top,
            confidence=confidence,
            method="heuristic",
            features=features,
            missing_signals=missing,
            evidence=evidence[top],
        )
