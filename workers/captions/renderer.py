"""Bounded ASS/SRT/VTT generation on the canonical source timeline.

Text is always data. Only this module creates ASS override instructions;
client text cannot create font, path, animation or drawing instructions.
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

from workers.rendering.media import MediaError

FONT_DIRECTORY = Path(__file__).parent / "fonts"
FONT_HASHES = {
    "DejaVuSans.ttf": "7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954",
    "DejaVuSans-Bold.ttf": "e6476c1b80502924294eed40894c5b18e06c181444ca953e5334262df9c27724",
    # SIL OFL 1.1, from github.com/google/fonts (ofl/anton, ofl/bebasneue, ofl/poppins).
    "Anton-Regular.ttf": "a4ba3a92350ebb031da0cb47630ac49eb265082ca1bc0450442f4a83ab947cab",
    "BebasNeue-Regular.ttf": "08e4623805102d819f58601e46e345648846075e363b2ceb23313c2d1c83ec73",
    "Poppins-Bold.ttf": "983676516167748b74de6f4771fb384c664fd913acb8b471122ecacf5da5ea6c",
    "Poppins-Black.ttf": "d82aaaf98a9283f9a8edd24e51173337d8eaf09e25cd3d98831f8ec8461748a1",
}
# ASS family name -> (regular file, bold file, fixed ASS bold flag or None to follow "bold").
# Single-weight families pin the flag so libass never synthesizes a fake bold.
_FONTS = {
    "DejaVu Sans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", None),
    "Poppins": ("Poppins-Bold.ttf", "Poppins-Bold.ttf", True),
    "Poppins Black": ("Poppins-Black.ttf", "Poppins-Black.ttf", False),
    "Anton": ("Anton-Regular.ttf", "Anton-Regular.ttf", False),
    "Bebas Neue": ("BebasNeue-Regular.ttf", "BebasNeue-Regular.ttf", False),
}


def font_file(options: dict) -> str:
    """File used both by libass (via fontsdir) and by the smart-layout measurer."""
    regular, bold, _ = _FONTS[options["font_family"]]
    return bold if options["bold"] else regular


def _ass_bold(options: dict) -> bool:
    fixed = _FONTS[options["font_family"]][2]
    return options["bold"] if fixed is None else fixed
_PRESETS = {
    "Minimal": {"font_size": 52, "max_words": 7, "outline": 2, "shadow": 0},
    "Bold": {"font_size": 68, "max_words": 5, "bold": True, "outline": 4},
    "Podcast": {"font_size": 58, "max_words": 6, "background": True, "outline": 6},
    "Dynamic": {"font_size": 68, "max_words": 3, "bold": True, "outline": 4},
    "Karaoke": {"font_size": 64, "max_words": 6, "bold": True, "outline": 3, "karaoke": True},
    "Clean": {"font_size": 58, "max_words": 6, "outline": 2, "shadow": 2},
    # Word-by-word sweep in a strong accent color: big, short, high contrast.
    "Hormozi": {
        "font_size": 76,
        "max_words": 3,
        "bold": True,
        "outline": 5,
        "shadow": 2,
        "karaoke": True,
        "pop": True,
        "highlight_color": "#FFE600",
        "font_family": "Poppins Black",
    },
    "Neon": {
        "font_size": 66,
        "max_words": 4,
        "bold": True,
        "outline": 4,
        "shadow": 4,
        "karaoke": True,
        "pop": True,
        "highlight_color": "#00E5FF",
        "outline_color": "#5B2BE0",
        "font_family": "Poppins",
    },
    # One or two huge words at a time.
    "Impacto": {
        "font_size": 88,
        "max_words": 2,
        "bold": True,
        "outline": 7,
        "pop": True,
        "outline_color": "#000000",
        "font_family": "Anton",
    },
    # Dark text on a solid yellow box.
    "Caixa": {
        "font_size": 60,
        "max_words": 4,
        "bold": True,
        "background": True,
        "outline": 8,
        "pop": True,
        "primary_color": "#101010",
        "background_color": "#FFD43B",
        "font_family": "Bebas Neue",
    },
}
_POP = "{\\fscx70\\fscy70\\t(0,140,\\fscx100\\fscy100)}"  # Scale-in; only this module emits it.
_SMART_FLAGS = ("punctuation_breaks", "keyword_emphasis", "emoji", "speaker_aware", "dynamic_position")
_DEFAULT = {
    "preset": "Minimal",
    "font_family": "DejaVu Sans",
    "font_size": 52,
    "x": 0.5,
    "y": 0.82,
    "max_words": 7,
    "primary_color": "#FFFFFF",
    "highlight_color": "#FFD43B",
    "outline_color": "#101010",
    "background_color": "#101010",
    "background": False,
    "bold": False,
    "karaoke": False,  # Word-by-word color sweep; needs word-aligned timestamps.
    "pop": False,  # Short scale-in at the start of each caption.
    "outline": 2,
    "shadow": 0,
}
_ACTUAL_TIMESTAMPS = {"actual", "aligned", "word", "word_aligned", "asr", "asr_word", "whisper"}


def _invalid() -> MediaError:
    return MediaError("caption_invalid", "As opções ou os tempos das legendas são inválidos.")


def _integer(value: object, minimum: int, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise _invalid()
    return value


def _number(value: object, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid()
    value = float(value)
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise _invalid()
    return value


def caption_style(value: str | dict = "Minimal") -> dict:
    """Resolve only supported controls; no arbitrary ASS/filter/font parameters."""
    options = {"preset": value} if isinstance(value, str) else value
    if not isinstance(options, dict) or set(options) - set(_DEFAULT):
        raise _invalid()
    preset = options.get("preset", "Minimal")
    if not isinstance(preset, str) or preset not in _PRESETS:
        raise _invalid()
    result = {**_DEFAULT, **_PRESETS[preset], **options, "preset": preset}
    if not isinstance(result["font_family"], str) or result["font_family"] not in _FONTS:
        raise _invalid()
    result["font_size"] = _integer(result["font_size"], 28, 100)
    result["max_words"] = _integer(result["max_words"], 1, 12)
    result["x"] = _number(result["x"], 0.1, 0.9)
    result["y"] = _number(result["y"], 0.1, 0.9)
    result["outline"] = _number(result["outline"], 0, 8)
    result["shadow"] = _number(result["shadow"], 0, 6)
    for key in ("background", "bold", "karaoke", "pop"):
        if not isinstance(result[key], bool):
            raise _invalid()
    for key in ("primary_color", "highlight_color", "outline_color", "background_color"):
        if not isinstance(result[key], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", result[key]):
            raise _invalid()
        result[key] = result[key].upper()
    return result


def smart_options(value: object) -> dict:
    """Validate opt-in smart caption controls; unknown keys are rejected."""
    if not isinstance(value, dict) or set(value) - {"version", "max_lines", *_SMART_FLAGS}:
        raise _invalid()
    if value.get("version", "smart-captions-v1") != "smart-captions-v1":
        raise _invalid()
    result = {"max_lines": _integer(value.get("max_lines", 2), 1, 2)}
    for key in _SMART_FLAGS:
        flag = value.get(key, key == "punctuation_breaks")
        if not isinstance(flag, bool):
            raise _invalid()
        result[key] = flag
    return result


def _turns(items: object) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 1000:
        raise _invalid()
    result = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"start_us", "end_us", "speaker"}:
            raise _invalid()
        start = _integer(item["start_us"], 0, 86_400_000_000)
        end = _integer(item["end_us"], 1, 86_400_000_000)
        if end <= start or not re.fullmatch(r"speaker_[0-9]{2}", str(item["speaker"])):
            raise _invalid()
        result.append({"start_us": start, "end_us": end, "speaker": item["speaker"]})
    return result


def _regions(items: object) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 400:
        raise _invalid()
    result = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"time_us", "kind", "x", "y", "width", "height"}:
            raise _invalid()
        if item["kind"] not in {"face", "head", "body"}:
            raise _invalid()
        result.append(
            {
                "time_us": _integer(item["time_us"], 0, 86_400_000_000),
                "kind": item["kind"],
                **{k: _number(item[k], 0, 1) for k in ("x", "y", "width", "height")},
            }
        )
    return result


def _clean_text(text: object) -> str:
    if not isinstance(text, str) or len(text) > 2000:
        raise _invalid()
    # Strip markup and control characters from textual exports too. A literal
    # arrow cannot inject an SRT/VTT cue delimiter on a new line.
    text = re.sub(r"<[^>]*>", "", text)
    text = " ".join("".join(c for c in text if c >= " " or c in "\n\t").split())
    return text.replace("-->", "→")


def ass_text(text: str) -> str:
    # Fullwidth characters deliberately render as literal data, never overrides
    # or ASS \N / \h / drawing commands supplied by a transcript.
    return _clean_text(text).replace("\\", "＼").replace("{", "｛").replace("}", "｝")


def _color(value: str, alpha: str = "00") -> str:
    return f"&H{alpha}{value[5:7]}{value[3:5]}{value[1:3]}"


def _stamp(us: int, *, ass: bool = False, vtt: bool = False) -> str:
    units = us // (10_000 if ass else 1000)
    scale = 100 if ass else 1000
    hours, remaining = divmod(units, 3600 * scale)
    minutes, remaining = divmod(remaining, 60 * scale)
    seconds, fraction = divmod(remaining, scale)
    if ass:
        return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"
    separator = "." if vtt else ","
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{fraction:03}"


def _items(items: list[dict] | None, start_us: int, end_us: int) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 5000:
        raise _invalid()
    result = []
    previous_start = -1
    for item in items:
        if not isinstance(item, dict):
            raise _invalid()
        start = _integer(item.get("start_us"), 0, 86_400_000_000)
        end = _integer(item.get("end_us"), 1, 86_400_000_000)
        if end <= start or start < previous_start:
            raise _invalid()
        previous_start = start
        text = _clean_text(item.get("text"))
        timestamp_source = item.get("timestamp_source", "unknown")
        if not isinstance(timestamp_source, str) or len(timestamp_source) > 64:
            raise _invalid()
        if text and end > start_us and start < end_us:
            result.append(
                {
                    "start_us": max(start, start_us) - start_us,
                    "end_us": min(end, end_us) - start_us,
                    "text": text,
                    "timestamp_source": timestamp_source,
                }
            )
    return result


def _word_cues(words: list[dict], maximum: int, breaks_us: list[int] | None = None) -> list[dict]:
    groups: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        # Prevent karaoke overlaps and stop a displayed phrase at a real pause.
        if current and (
            len(current) >= maximum
            or word["start_us"] - current[-1]["end_us"] > 450_000
            or any(
                current[0]["start_us"] < boundary <= word["start_us"]
                for boundary in (breaks_us or [])
            )
        ):
            groups.append(current)
            current = []
        current.append(word)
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


class CaptionRenderer:
    def __init__(self):
        self.font_directory = FONT_DIRECTORY.resolve()

    def verify_fonts(self) -> None:
        for name, expected in FONT_HASHES.items():
            try:
                digest = hashlib.sha256((self.font_directory / name).read_bytes()).hexdigest()
            except OSError:
                raise MediaError(
                    "caption_font_missing", "A fonte licenciada não está disponível."
                ) from None
            if digest != expected:
                raise MediaError(
                    "caption_font_invalid", "A fonte licenciada não corresponde à versão aprovada."
                )

    def write(
        self,
        directory: Path,
        *,
        start_us: int,
        end_us: int,
        words: list[dict] | None = None,
        segments: list[dict] | None = None,
        style: str | dict = "Minimal",
        breaks_us: list[int] | None = None,
        emphasis: list[dict] | None = None,
        smart: dict | None = None,
        speaker_turns: list[dict] | None = None,
        subject_regions: list[dict] | None = None,
        lower_third: dict | None = None,
        canvas: tuple[int, int] = (1080, 1920),
    ) -> dict:
        from backend.schemas.output import validate_canvas

        canvas = validate_canvas(canvas)
        start_us = _integer(start_us, 0, 86_400_000_000)
        end_us = _integer(end_us, 1, 86_400_000_000)
        if end_us <= start_us:
            raise _invalid()
        if breaks_us is not None and (
            not isinstance(breaks_us, list)
            or len(breaks_us) > 63
            or any(
                not isinstance(boundary, int)
                or isinstance(boundary, bool)
                or not start_us < boundary < end_us
                for boundary in breaks_us
            )
            or breaks_us != sorted(set(breaks_us))
        ):
            raise _invalid()
        relative_breaks = [boundary - start_us for boundary in (breaks_us or [])]
        options = caption_style(style)
        word_items, segment_items = (
            _items(words, start_us, end_us),
            _items(segments, start_us, end_us),
        )
        warnings = []
        highlights = _items(emphasis, start_us, end_us)
        valid_highlights = []
        for highlight in highlights:
            if highlight["end_us"] // 10_000 <= highlight["start_us"] // 10_000:
                warnings.append("EMPHASIS_BELOW_ASS_TIME_RESOLUTION")
                continue
            if any(
                all(word[k] == highlight[k] for k in ("start_us", "end_us", "text"))
                and word["timestamp_source"] in _ACTUAL_TIMESTAMPS
                for word in word_items
            ):
                valid_highlights.append(highlight)
            else:
                warnings.append("EMPHASIS_REQUIRES_MATCHING_ALIGNED_WORD")
        karaoke = options["karaoke"]
        actual = (
            bool(word_items)
            and all(w["timestamp_source"] in _ACTUAL_TIMESTAMPS for w in word_items)
            and all(
                a["end_us"] <= b["start_us"]
                for a, b in zip(word_items, word_items[1:], strict=False)
            )
        )
        if karaoke and not actual:
            karaoke = False
            warnings.append("KARAOKE_REQUIRES_ACTUAL_WORD_TIMESTAMPS")
        layout = None
        if smart is not None:
            from workers.captions.smart import SmartLayout

            # Turns/regions arrive on the same output timeline as the words.
            turns = [
                {**t, "start_us": max(t["start_us"], start_us) - start_us,
                 "end_us": min(t["end_us"], end_us) - start_us}
                for t in _turns(speaker_turns)
                if t["end_us"] > start_us and t["start_us"] < end_us
            ]
            regions = [
                {**r, "time_us": r["time_us"] - start_us}
                for r in _regions(subject_regions)
                if start_us <= r["time_us"] < end_us
            ]
            layout = SmartLayout(options, smart_options(smart), self.font_directory, canvas=canvas)
        if layout is not None and word_items:
            cues = layout.group(word_items, options["max_words"], relative_breaks)
        else:
            cues = (
                _word_cues(word_items, options["max_words"], relative_breaks) if word_items else []
            )
        # Partial ASR alignment must not silently omit entire segments. Such
        # segments retain their real segment interval and plain text, without
        # manufacturing individual word timestamps.
        for segment in segment_items:
            if not any(
                w["start_us"] < segment["end_us"] and w["end_us"] > segment["start_us"]
                for w in word_items
            ):
                cues.append({**segment, "words": []})
        if word_items and any(not cue["words"] for cue in cues):
            warnings.append("PARTIAL_WORD_TIMESTAMPS_SEGMENT_FALLBACK")
        cues.sort(key=lambda cue: cue["start_us"])
        # Segment timestamps alone cannot split a sentence into invented word
        # timing. Max words applies to display line width, not fabricated cues.
        self.verify_fonts()
        directory = Path(directory).resolve()
        try:
            directory.mkdir(parents=False, exist_ok=False)
        except OSError:
            raise MediaError(
                "caption_output_exists", "A pasta das legendas já existe ou está indisponível."
            ) from None
        header = "\n".join(
            [
                "[Script Info]",
                "ScriptType: v4.00+",
                f"PlayResX: {canvas[0]}",
                f"PlayResY: {canvas[1]}",
                "WrapStyle: 0",
                "ScaledBorderAndShadow: yes",
                "",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                "Style: Default,"
                + options["font_family"]
                + ","
                + ",".join(
                    [
                        str(options["font_size"]),
                        _color(options["highlight_color"] if karaoke else options["primary_color"]),
                        _color(options["primary_color"]),
                        _color(
                            options["background_color"]
                            if options["background"]
                            else options["outline_color"]
                        ),
                        _color(options["background_color"], "40"),
                        "-1" if _ass_bold(options) else "0",
                        "0",
                        "0",
                        "0",
                        "100",
                        "100",
                        "0",
                        "0",
                        "3" if options["background"] else "1",
                        str(options["outline"]),
                        str(options["shadow"]),
                        "5",
                        "70",
                        "70",
                        "120",
                        "1",
                    ]
                ),
                "",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            ]
        )
        ass_lines, srt_lines, vtt_lines = [header], [], ["WEBVTT", ""]
        if lower_third is not None:
            ass_lines = self._lower_third(header, lower_third, end_us - start_us, canvas=canvas)
        applied_highlights = []
        report = None
        if layout is not None:
            report = self._smart_plan(
                cues, layout, turns, regions, valid_highlights, karaoke, warnings
            )
        for index, cue in enumerate(cues, 1):
            if cue["end_us"] - cue["start_us"] < 10_000:
                continue
            if layout is not None:
                active = [
                    h
                    for h in valid_highlights
                    if cue["start_us"] <= h["start_us"] < h["end_us"] <= cue["end_us"]
                ]
                if not karaoke:
                    applied_highlights.extend(active)
                ass_lines.extend(
                    self._smart_cue(cue, layout, options, karaoke, active, regions, report)
                )
                srt_lines.extend(
                    [
                        str(index),
                        f"{_stamp(cue['start_us'])} --> {_stamp(cue['end_us'])}",
                        cue["text"],
                        "",
                    ]
                )
                voice = f"<v {cue['speaker']}>" if cue.get("speaker") else ""
                vtt_lines.extend(
                    [
                        f"{_stamp(cue['start_us'], vtt=True)} --> {_stamp(cue['end_us'], vtt=True)}",
                        voice + cue["text"],
                        "",
                    ]
                )
                continue
            text = ass_text(cue["text"])
            if karaoke and cue["words"]:
                parts, cursor = [], cue["start_us"] // 10_000
                for word in cue["words"]:
                    start_tick, end_tick = word["start_us"] // 10_000, word["end_us"] // 10_000
                    if start_tick > cursor:
                        parts.append("{\\k" + str(start_tick - cursor) + "} ")
                    duration = max(1, end_tick - start_tick)
                    parts.append("{\\kf" + str(duration) + "}" + ass_text(word["text"]) + " ")
                    cursor = start_tick + duration
                text = "".join(parts).rstrip()
            else:
                split = text.split()
                text = "\\N".join(
                    " ".join(split[i : i + options["max_words"]])
                    for i in range(0, len(split), options["max_words"])
                )
            position = (
                "{\\an5\\pos("
                + str(round(options["x"] * canvas[0]))
                + ","
                + str(round(options["y"] * canvas[1]))
                + ")}"
            )
            if options["preset"] == "Dynamic":
                position += "{\\fad(60,60)}"
            if options["pop"]:
                position += _POP
            active = [
                h
                for h in valid_highlights
                if cue["start_us"] <= h["start_us"] < h["end_us"] <= cue["end_us"]
            ]
            if active and not karaoke:
                applied_highlights.extend(active)
                boundaries = sorted(
                    {
                        cue["start_us"],
                        cue["end_us"],
                        *(h[k] for h in active for k in ("start_us", "end_us")),
                    }
                )
                # Emit stable text throughout a cue; color only the grounded word
                # in its measured interval. SRT/VTT remain plain text.
                stable_position = position.replace("{\\fad(60,60)}", "").replace(_POP, "")
                for a, b in zip(boundaries, boundaries[1:], strict=False):
                    if _stamp(a, ass=True) == _stamp(b, ass=True):
                        continue
                    parts = []
                    for word in cue["words"]:
                        highlighted = any(
                            a >= h["start_us"]
                            and b <= h["end_us"]
                            and all(word[k] == h[k] for k in ("start_us", "end_us", "text"))
                            for h in active
                        )
                        escaped = ass_text(word["text"])
                        if highlighted:
                            escaped = (
                                "{\\1c"
                                + _color(options["highlight_color"])
                                + "&}"
                                + escaped
                                + "{\\1c"
                                + _color(options["primary_color"])
                                + "&}"
                            )
                        parts.append(escaped)
                    colored = " ".join(parts)
                    ass_lines.append(
                        f"Dialogue: 0,{_stamp(a, ass=True)},{_stamp(b, ass=True)},Default,,0,0,0,,{stable_position}{colored}"
                    )
            else:
                if active and karaoke:
                    warnings.append("EMPHASIS_KARAOKE_USES_EXISTING_HIGHLIGHT")
                ass_lines.append(
                    f"Dialogue: 0,{_stamp(cue['start_us'], ass=True)},{_stamp(cue['end_us'], ass=True)},Default,,0,0,0,,{position}{text}"
                )
            srt_lines.extend(
                [
                    str(index),
                    f"{_stamp(cue['start_us'])} --> {_stamp(cue['end_us'])}",
                    cue["text"],
                    "",
                ]
            )
            vtt_lines.extend(
                [
                    f"{_stamp(cue['start_us'], vtt=True)} --> {_stamp(cue['end_us'], vtt=True)}",
                    cue["text"],
                    "",
                ]
            )
        paths = {
            "ass": directory / "captions.ass",
            "srt": directory / "captions.srt",
            "vtt": directory / "captions.vtt",
        }
        for key, lines in (("ass", ass_lines), ("srt", srt_lines), ("vtt", vtt_lines)):
            try:
                with paths[key].open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write("\n".join(lines) + "\n")
            except OSError:
                raise MediaError(
                    "caption_write_failed", "Não foi possível gravar as legendas locais."
                ) from None
        return {
            "paths": {key: str(path) for key, path in paths.items()},
            "style": options,
            "cue_count": len(cues),
            "karaoke_enabled": karaoke,
            # Only requested highlights: the AI reviewer checks these against the compiled plan.
            # Smart keyword highlights are reported separately in ``smart.keyword_highlights``.
            "emphasis_applied": [
                item
                for item in ({k: h[k] for k in ("start_us", "end_us", "text")} for h in applied_highlights)
                if report is None or item not in report["keyword_highlights"]
            ],
            "warnings": warnings,
            "timeline": {
                "source_start_us": start_us,
                "source_end_us": end_us,
                "output_origin_us": 0,
                "ass_quantum_us": 10_000,
            },
            "font_sha256": FONT_HASHES.copy(),
            **({"smart": report} if report is not None else {}),
        }

    @staticmethod
    def _lower_third(header, value, duration_us, canvas=(1080, 1920)):
        """Brand name card in the lower-left safe area; text is escaped data."""
        if not isinstance(value, dict) or set(value) - {
            "title", "subtitle", "duration_us", "text_color", "accent_color"
        }:
            raise _invalid()
        title = _clean_text(value.get("title"))
        subtitle = _clean_text(value.get("subtitle") or "")
        if not 1 <= len(title) <= 60 or len(subtitle) > 60:
            raise _invalid()
        until = min(_integer(value.get("duration_us"), 2_000_000, 6_000_000), duration_us)
        colors = {}
        for key in ("text_color", "accent_color"):
            color = value.get(key)
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise _invalid()
            colors[key] = color.upper()
        style = (
            "Style: LowerThird,DejaVu Sans,52,"
            + ",".join([
                _color(colors["text_color"]), _color(colors["text_color"]),
                _color(colors["accent_color"]), _color(colors["accent_color"], "30"),
                "-1", "0", "0", "0", "100", "100", "0", "0", "3", "14", "0", "1",
                str(round(70 * canvas[0] / 1080)), str(round(70 * canvas[0] / 1080)),
                str(round(300 * canvas[1] / 1920)), "1",
            ])
        )
        lines = header.split("\n")
        lines.insert(lines.index("[Events]") - 1, style)
        text = ass_text(title) + ("\\N{\\fs38\\b0}" + ass_text(subtitle) if subtitle else "")
        return [
            "\n".join(lines),
            f"Dialogue: 1,{_stamp(0, ass=True)},{_stamp(until, ass=True)},LowerThird,,0,0,0,,"
            "{\\fad(250,250)}" + text,
        ]

    @staticmethod
    def _smart_plan(cues, layout, turns, regions, highlights, karaoke, warnings) -> dict:
        """Choose per-cue accents before writing; text and timings are unchanged."""
        from workers.captions.smart import (
            MAX_KEYWORDS,
            MAX_SYMBOLS,
            SPEAKER_COLORS,
            keyword_index,
            speaker_for,
            symbol_for,
        )

        smart = layout.smart
        report = {
            "version": "smart-captions-v1",
            "line_capacity_px": round(layout.capacity),
            "max_lines": smart["max_lines"],
            "keyword_highlights": [],
            "symbols": [],
            "speaker_cues": 0,
            "scaled_cues": 0,
            "safe_area_moves": 0,
            "subject_moves": 0,
            "estimated_text_bounds": True,
        }
        if smart["keyword_emphasis"]:
            if karaoke:
                warnings.append("KEYWORD_EMPHASIS_SKIPPED_FOR_KARAOKE")
            else:
                previous = False
                for cue in cues:
                    already = any(
                        cue["start_us"] <= h["start_us"] < h["end_us"] <= cue["end_us"]
                        for h in highlights
                    )
                    index = None if already or previous else keyword_index(cue["words"])
                    previous = index is not None
                    if index is None or len(report["keyword_highlights"]) >= MAX_KEYWORDS:
                        continue
                    word = cue["words"][index]
                    if word["end_us"] // 10_000 <= word["start_us"] // 10_000:
                        continue
                    item = {k: word[k] for k in ("start_us", "end_us", "text")}
                    highlights.append(item)
                    report["keyword_highlights"].append(item)
        if smart["emoji"]:
            previous = False
            for cue in cues:
                symbol = None if previous else symbol_for(cue["words"])
                previous = symbol is not None and len(report["symbols"]) < MAX_SYMBOLS
                if previous:
                    cue["symbol"] = symbol
                    report["symbols"].append({"start_us": cue["start_us"], "symbol": symbol})
        if smart["speaker_aware"]:
            if not turns:
                warnings.append("SPEAKER_TURNS_UNAVAILABLE")
            else:
                order = {}
                for cue in cues:
                    label = speaker_for(cue, turns)
                    if label is None:
                        continue
                    order.setdefault(label, len(order))
                    cue["speaker"] = label
                    report["speaker_cues"] += 1
                    if order[label] and not karaoke:
                        cue["speaker_color"] = SPEAKER_COLORS[order[label] % len(SPEAKER_COLORS)]
                if karaoke and order:
                    warnings.append("SPEAKER_COLORS_SKIPPED_FOR_KARAOKE")
        if smart["dynamic_position"] and not regions:
            warnings.append("SUBJECT_REGIONS_UNAVAILABLE")
        return report

    @staticmethod
    def _smart_cue(cue, layout, options, karaoke, active, regions, report) -> list[str]:
        from workers.captions.smart import clear_position

        words = cue["words"] or [
            {"text": token} for token in _clean_text(cue["text"]).split()
        ]
        tokens = [w["text"] for w in words]
        if layout.smart["dynamic_position"] and regions:
            geometry, moved = clear_position(layout, tokens, cue, regions)
            report["subject_moves"] += int(moved)
        else:
            geometry = layout.geometry(tokens, options["y"])
        report["scaled_cues"] += int(geometry["scaled"])
        report["safe_area_moves"] += int(geometry["moved_for_safe_area"])
        split = len(geometry["lines"][0])
        base = cue.get("speaker_color", options["primary_color"])
        prefix = "{\\an5\\pos(" + str(round(options["x"] * layout.width)) + "," + str(geometry["y_px"]) + ")}"
        if geometry["scaled"]:
            prefix += "{\\fs" + str(geometry["font_size"]) + "}"
        if base != options["primary_color"]:
            prefix += "{\\1c" + _color(base) + "&}"
        fade = "{\\fad(60,60)}" if options["preset"] == "Dynamic" else ""
        if options["pop"]:
            fade += _POP
        symbol = (" " + cue["symbol"]) if cue.get("symbol") else ""

        def joined(parts):
            return " ".join(parts[:split]) + ("\\N" + " ".join(parts[split:]) if parts[split:] else "")

        start, end = cue["start_us"], cue["end_us"]
        if karaoke and cue["words"]:
            parts, cursor = [], start // 10_000
            for word in cue["words"]:
                start_tick, end_tick = word["start_us"] // 10_000, word["end_us"] // 10_000
                gap = "{\\k" + str(start_tick - cursor) + "}" if start_tick > cursor else ""
                duration = max(1, end_tick - start_tick)
                parts.append(gap + "{\\kf" + str(duration) + "}" + ass_text(word["text"]))
                cursor = start_tick + duration
            return [
                f"Dialogue: 0,{_stamp(start, ass=True)},{_stamp(end, ass=True)},Default,,0,0,0,,{prefix}{fade}{joined(parts)}{symbol}"
            ]
        if not active:
            text = joined([ass_text(t) for t in tokens])
            return [
                f"Dialogue: 0,{_stamp(start, ass=True)},{_stamp(end, ass=True)},Default,,0,0,0,,{prefix}{fade}{text}{symbol}"
            ]
        lines = []
        boundaries = sorted({start, end, *(h[k] for h in active for k in ("start_us", "end_us"))})
        for a, b in zip(boundaries, boundaries[1:], strict=False):
            if _stamp(a, ass=True) == _stamp(b, ass=True):
                continue
            parts = []
            for word in cue["words"]:
                escaped = ass_text(word["text"])
                if any(
                    a >= h["start_us"]
                    and b <= h["end_us"]
                    and all(word[k] == h[k] for k in ("start_us", "end_us", "text"))
                    for h in active
                ):
                    escaped = (
                        "{\\1c" + _color(options["highlight_color"]) + "&}"
                        + escaped
                        + "{\\1c" + _color(base) + "&}"
                    )
                parts.append(escaped)
            lines.append(
                f"Dialogue: 0,{_stamp(a, ass=True)},{_stamp(b, ass=True)},Default,,0,0,0,,{prefix}{joined(parts)}{symbol}"
            )
        return lines
