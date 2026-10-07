"""Short, grounded thumbnail title/CTA suggestions — never misleading clickbait.

A title must reuse words actually spoken in the clip. The optional local LLM
may phrase it; its answer is accepted only after the same grounding and
anti-clickbait checks, otherwise a deterministic key phrase is used.
"""

from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, ConfigDict, Field

MAX_TITLE = 40
MAX_CTA = 24
CLICKBAIT = (
    "voce nao vai acreditar", "nao vai acreditar", "chocante", "inacreditavel", "ninguem te conta",
    "ninguem conta", "o segredo que", "garantido", "100%", "urgente", "milagre", "you wont believe",
    "shocking", "secret they", "guaranteed",
)
CTAS = {
    "podcast": "Trecho do episódio", "interview": "Trecho da entrevista",
    "educational": "Entenda o conceito", "tutorial": "Veja o passo a passo",
    "technology": "Entenda como funciona", "product": "Veja os detalhes",
    "gameplay": "Momento da partida", "vlog": "Acompanhe", "storytelling": "Ouça a história",
    "motivational": "Reflita sobre isso", "news": "Entenda o fato",
}
STOP = frozenset("a o e de da do das dos em no na um uma que para com por se the and of to in".split())


class ThumbnailText(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=3, max_length=MAX_TITLE)
    cta: str | None = Field(default=None, max_length=MAX_CTA)


def folded(text: str) -> str:
    value = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in value if not unicodedata.combining(c))


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", folded(text)) if len(w) >= 4 and w not in STOP}


def clickbait_issues(text: str) -> list[str]:
    issues = []
    lowered = folded(text)
    if any(pattern in lowered for pattern in CLICKBAIT):
        issues.append("MISLEADING_PHRASE")
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 6 and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        issues.append("ALL_CAPS")
    if re.search(r"[!?]{2,}", text):
        issues.append("REPEATED_PUNCTUATION")
    if any(ord(c) < 32 or c in "{}<>\\" for c in text):
        issues.append("MARKUP")
    return issues


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split()).strip(" .,;:!?")
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.strip(" .,;:") or text[:limit]


def grounded(title: str, transcript_text: str) -> bool:
    return bool(words(title) & words(transcript_text))


class ThumbnailTextAgent:
    def __init__(self, provider=None, model="", timeout_seconds=15):
        self.provider, self.model, self.timeout_seconds = provider, model, timeout_seconds

    def suggest(self, understanding, transcript_text: str) -> dict:
        category = understanding.category.category
        cta = CTAS.get(category)
        phrases = [p for p in understanding.key_phrases if p.strip()]
        fallback = shorten(phrases[0], MAX_TITLE) if phrases else None
        report = {"version": "thumbnail-text-v1", "method": "key_phrase", "title": fallback,
                  "cta": cta, "llm_status": "not_requested", "rejected": []}
        if self.provider is not None and getattr(self.provider, "is_local", False) is True:
            try:
                response = self.provider.generate_structured_output(
                    {"task": "thumbnail_title", "category": category, "key_phrases": phrases[:6],
                     "rules": ["max 40 characters", "use words spoken in the clip",
                               "no clickbait, no promises, no all caps"]},
                    schema=ThumbnailText, model=self.model, timeout_seconds=self.timeout_seconds,
                )
                value = (
                    ThumbnailText.model_validate_json(response)
                    if isinstance(response, (str, bytes))
                    else ThumbnailText.model_validate(
                        response.model_dump() if hasattr(response, "model_dump") else response
                    )
                )
                issues = clickbait_issues(value.title) + (
                    clickbait_issues(value.cta) if value.cta else []
                )
                if not grounded(value.title, transcript_text):
                    issues.append("TITLE_NOT_GROUNDED_IN_SPEECH")
                if issues:
                    report.update(llm_status="rejected", rejected=sorted(set(issues)))
                else:
                    report.update(method="local_llm", llm_status="applied",
                                  title=shorten(value.title, MAX_TITLE),
                                  cta=shorten(value.cta, MAX_CTA) if value.cta else cta)
            except Exception:
                report["llm_status"] = "fallback"
        if report["title"] and (clickbait_issues(report["title"]) or not grounded(report["title"], transcript_text)):
            report.update(title=None, method="none")
        return report
