"""Opt-in smart caption layout: grouping, adaptive wrapping, safe area and accents.

Used only when a revision explicitly enables smart captions; the legacy caption
path stays byte-identical. Text remains data: this module returns word groups,
line splits and measured geometry. ASS override tags are created only by the
caption renderer, never from transcript text.
"""

from __future__ import annotations

import math
import re
import struct
import unicodedata
from functools import lru_cache
from pathlib import Path

VERSION = "smart-captions-v1"
PLAY_WIDTH, PLAY_HEIGHT = 1080, 1920
# Same 6% protection used by the subject-aware layout agent.
SAFE_MARGIN_X = round(0.06 * PLAY_WIDTH)
SAFE_MARGIN_Y = round(0.06 * PLAY_HEIGHT)
PAUSE_BREAK_US = 450_000
REGION_WINDOW_US = 500_000
MIN_FONT_SIZE = 28
SENTENCE_END = re.compile(r"[.!?…]+[\"'”’)\]]*$")
CLAUSE_END = re.compile(r"[,;:]+[\"'”’)\]]*$")
SPEAKER_COLORS = ("#FFFFFF", "#8FE3FF", "#B8F28B", "#FFC2E2")
POSITION_CANDIDATES = (0.82, 0.70, 0.30, 0.20)
MAX_KEYWORDS = 24
MAX_SYMBOLS = 6

STOPWORDS = frozenset(
    """
    a o as os um uma uns umas de da do das dos em na no nas nos por para pra com sem
    que se mas ou e é ser são foi era isso essa esse esta este aquilo aquele aquela
    eu tu ele ela nós vós eles elas você vocês meu minha seu sua nosso nossa muito
    muita mais menos também ainda então porque quando onde como qual quais quem
    aqui ali lá já não sim tem têm ter está estão estava fazer faz pode podem
    the a an of to in on for with without and or but is are was were be been being
    this that these those it its they them their we our you your he she his her
    very more less also still then because when where how what which who here there
    have has had do does did can could would should will just not yes about really
    """.split()
)
# Only symbols present in the bundled, hash-verified DejaVu Sans fonts. Color
# emoji are not rendered: libass would fall back to missing glyph boxes.
SYMBOLS = {
    "importante": "⚠", "atencao": "⚠", "cuidado": "⚠", "alerta": "⚠",
    "important": "⚠", "warning": "⚠", "careful": "⚠",
    "rapido": "⚡", "energia": "⚡", "velocidade": "⚡", "fast": "⚡", "energy": "⚡",
    "amor": "❤", "love": "❤", "coracao": "❤",
    "musica": "♪", "music": "♪", "song": "♪", "cancao": "♪",
    "dica": "★", "ideia": "★", "tip": "★", "idea": "★", "segredo": "★", "secret": "★",
    "correto": "✔", "certo": "✔", "pronto": "✔", "correct": "✔", "done": "✔",
    "errado": "✖", "erro": "✖", "wrong": "✖", "mistake": "✖",
    "viagem": "✈", "travel": "✈", "voo": "✈", "flight": "✈",
    "telefone": "☎", "phone": "☎", "email": "✉", "mensagem": "✉", "message": "✉",
    "sistema": "⚙", "configuracao": "⚙", "settings": "⚙", "engine": "⚙", "motor": "⚙",
    "sol": "☀", "sun": "☀", "chuva": "☂", "rain": "☂", "neve": "❄", "snow": "❄",
    "feliz": "☺", "happy": "☺", "sorriso": "☺", "smile": "☺",
}
_ACTUAL = {"actual", "aligned", "word", "word_aligned", "asr", "asr_word", "whisper"}


def normalized(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in folded if c.isalnum())


class FontMetrics:
    """Bounded TrueType advance-width reader for the bundled, verified fonts.

    libass sizes text so that usWinAscent + usWinDescent equals the ASS font
    size; advances are scaled the same way. Kerning is ignored, so measured
    widths are an estimate that the safe-area margin absorbs.
    """

    def __init__(self, path: Path):
        data = Path(path).read_bytes()
        if not 1024 <= len(data) <= 4 * 1024 * 1024:
            raise ValueError("Unexpected font size")
        tables = {}
        count = struct.unpack_from(">H", data, 4)[0]
        for index in range(min(count, 64)):
            tag, _, offset, length = struct.unpack_from(">4sIII", data, 12 + 16 * index)
            if offset + length > len(data):
                raise ValueError("Truncated font table")
            tables[tag] = offset
        os2, hhea, hmtx, cmap = (tables[t] for t in (b"OS/2", b"hhea", b"hmtx", b"cmap"))
        ascent, descent = struct.unpack_from(">HH", data, os2 + 74)
        self.height = ascent + descent
        metrics = struct.unpack_from(">H", data, hhea + 34)[0]
        self.advances = [struct.unpack_from(">H", data, hmtx + 4 * i)[0] for i in range(metrics)]
        self.glyphs = self._cmap(data, cmap)
        if self.height <= 0 or not self.advances:
            raise ValueError("Invalid font metrics")

    @staticmethod
    def _cmap(data, base):
        tables = struct.unpack_from(">H", data, base + 2)[0]
        for index in range(min(tables, 16)):
            platform, encoding, offset = struct.unpack_from(">HHI", data, base + 4 + 8 * index)
            start = base + offset
            if (platform, encoding) == (3, 1) and struct.unpack_from(">H", data, start)[0] == 4:
                return FontMetrics._format4(data, start)
        raise ValueError("Unicode BMP cmap required")

    @staticmethod
    def _format4(data, table):
        double = struct.unpack_from(">H", data, table + 6)[0]
        count = double // 2
        ends, starts = table + 14, table + 16 + double
        deltas, ranges = starts + double, starts + 2 * double
        mapping = {}
        for i in range(count):
            end, start = (struct.unpack_from(">H", data, p + 2 * i)[0] for p in (ends, starts))
            delta, offset = (struct.unpack_from(">H", data, p + 2 * i)[0] for p in (deltas, ranges))
            if start == 0xFFFF:
                continue
            for code in range(start, min(end, 0xFFFE) + 1):
                if offset == 0:
                    glyph = (code + delta) & 0xFFFF
                else:
                    glyph = struct.unpack_from(">H", data, ranges + 2 * i + offset + 2 * (code - start))[0]
                    glyph = (glyph + delta) & 0xFFFF if glyph else 0
                mapping[code] = glyph
        return mapping

    def width(self, text: str, size: float) -> float:
        total = 0
        for char in text:
            glyph = self.glyphs.get(ord(char), 0)
            total += self.advances[min(glyph, len(self.advances) - 1)]
        return total * size / self.height


@lru_cache(maxsize=4)
def metrics(path: str) -> FontMetrics:
    return FontMetrics(Path(path))


def line_capacity(x: float, width=PLAY_WIDTH) -> float:
    """Widest centered line (\\an5) that stays inside the horizontal safe area."""
    center = x * width
    margin = round(0.06 * width)
    return max(1.0, 2 * min(center - margin, width - margin - center))


class SmartLayout:
    def __init__(self, options: dict, smart: dict, font_directory: Path, *, canvas=(1080, 1920)):
        self.options, self.smart = options, smart
        from backend.schemas.output import validate_canvas

        self.width, self.height = validate_canvas(canvas)
        from workers.captions.renderer import font_file

        # Measure with the same file libass will draw, or wrapping would be wrong.
        self.font = metrics(str(Path(font_directory) / font_file(options)))
        self.size = options["font_size"]
        self.border = 2 * options["outline"] + options["shadow"]
        self.capacity = line_capacity(options["x"], self.width)
        self.max_lines = smart["max_lines"]

    def measure(self, words: list[str], size: float | None = None) -> float:
        return self.font.width(" ".join(words), size or self.size) + self.border

    def wrap(self, words: list[str]) -> tuple[list[list[str]], float]:
        """Balanced split into at most ``max_lines`` lines; returns the widest line."""
        whole = self.measure(words)
        if whole <= self.capacity or len(words) == 1 or self.max_lines == 1:
            return [words], whole
        best = None
        for split in range(1, len(words)):
            top, bottom = self.measure(words[:split]), self.measure(words[split:])
            widest = max(top, bottom)
            # Prefer readable clause breaks and a top line no longer than the bottom.
            penalty = 0 if CLAUSE_END.search(words[split - 1]) else 0.04 * self.capacity
            cost = widest + penalty + (0.01 * self.capacity if top > bottom else 0)
            if best is None or cost < best[0]:
                best = (cost, split, widest)
        _, split, widest = best
        return [words[:split], words[split:]], widest

    def fits(self, words: list[str]) -> bool:
        return self.wrap(words)[1] <= self.capacity

    def group(self, words: list[dict], maximum: int, breaks: list[int]) -> list[dict]:
        groups, current = [], []
        punctuation = self.smart["punctuation_breaks"]
        for word in words:
            if current and (
                len(current) >= maximum
                or word["start_us"] - current[-1]["end_us"] > PAUSE_BREAK_US
                or any(current[0]["start_us"] < b <= word["start_us"] for b in breaks)
                or not self.fits([w["text"] for w in [*current, word]])
            ):
                groups.append(current)
                current = []
            current.append(word)
            if punctuation and SENTENCE_END.search(word["text"]):
                groups.append(current)
                current = []
            elif (
                punctuation
                and CLAUSE_END.search(word["text"])
                and self.measure([w["text"] for w in current])
                >= 0.6 * self.capacity * self.max_lines
            ):
                groups.append(current)
                current = []
        if current:
            groups.append(current)
        return [
            {
                "start_us": g[0]["start_us"],
                "end_us": max(w["end_us"] for w in g),
                "text": " ".join(w["text"] for w in g),
                "words": g,
            }
            for g in groups
        ]

    def geometry(self, words: list[str], y: float) -> dict:
        lines, widest = self.wrap(words)
        size = self.size
        if widest > self.capacity:
            # One indivisible word wider than the safe width: shrink this cue only.
            size = max(MIN_FONT_SIZE, math.floor(self.size * self.capacity / widest))
        height = len(lines) * size * 1.2 + self.border
        center = y * self.height
        top = round(0.06 * self.height) + height / 2
        bottom = self.height - round(0.06 * self.height) - height / 2
        clamped = min(max(center, top), bottom)
        return {
            "lines": lines,
            "font_size": size,
            "scaled": size != self.size,
            "y_px": round(clamped),
            "moved_for_safe_area": round(clamped) != round(center),
            "width": min(widest, self.capacity) / self.width,
            "height": height / self.height,
        }


def keyword_index(words: list[dict]) -> int | None:
    """At most one aligned keyword per cue: numbers first, then the longest content word."""
    best = None
    for index, word in enumerate(words):
        if word.get("timestamp_source") not in _ACTUAL:
            continue
        token = normalized(word["text"])
        if not token or token in STOPWORDS:
            continue
        score = (2, len(token)) if any(c.isdigit() for c in token) else (1, len(token))
        if score[0] == 1 and len(token) < 7:
            continue
        if best is None or score > best[0]:
            best = (score, index)
    return None if best is None else best[1]


def symbol_for(words: list[dict]) -> str | None:
    for word in words:
        symbol = SYMBOLS.get(normalized(word["text"]))
        if symbol:
            return symbol
    return None


def speaker_for(cue: dict, turns: list[dict]) -> str | None:
    best, label = 0, None
    for turn in turns:
        overlap = min(cue["end_us"], turn["end_us"]) - max(cue["start_us"], turn["start_us"])
        if overlap > best:
            best, label = overlap, turn["speaker"]
    # Require a clear majority of the cue; ambiguous overlap stays uncolored.
    return label if best * 2 > cue["end_us"] - cue["start_us"] else None


def overlaps(geometry: dict, x: float, region: dict, canvas_height=PLAY_HEIGHT) -> bool:
    margin = 0.025 if region["kind"] in {"face", "head"} else 0.015
    left, right = x - geometry["width"] / 2, x + geometry["width"] / 2
    top = geometry["y_px"] / canvas_height - geometry["height"] / 2
    bottom = geometry["y_px"] / canvas_height + geometry["height"] / 2
    return (
        left < region["x"] + region["width"] + margin
        and right > region["x"] - margin
        and top < region["y"] + region["height"] + margin
        and bottom > region["y"] - margin
    )


def clear_position(layout: SmartLayout, words: list[str], cue: dict, regions: list[dict]):
    """Per-cue vertical position avoiding sampled subject boxes near the cue."""
    nearby = [
        r for r in regions
        if cue["start_us"] - REGION_WINDOW_US <= r["time_us"] <= cue["end_us"] + REGION_WINDOW_US
    ]
    preferred = layout.options["y"]
    geometry = layout.geometry(words, preferred)
    if not nearby or not any(overlaps(geometry, layout.options["x"], r, layout.height) for r in nearby):
        return geometry, False
    for y in POSITION_CANDIDATES:
        if y == preferred:
            continue
        candidate = layout.geometry(words, y)
        if not any(overlaps(candidate, layout.options["x"], r, layout.height) for r in nearby):
            return candidate, True
    return geometry, False
