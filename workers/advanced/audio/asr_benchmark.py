"""Reference metrics for optional ASR comparisons; no ASR engine replacement."""

import re
import unicodedata


def _distance(reference, hypothesis):
    if max(len(reference), len(hypothesis)) > 10000:
        raise ValueError("ASR comparison exceeds bounds")
    row = list(range(len(hypothesis) + 1))
    for index, symbol in enumerate(reference, 1):
        next_row = [index]
        for offset, predicted in enumerate(hypothesis, 1):
            next_row.append(min(row[offset] + 1, next_row[-1] + 1,
                                row[offset - 1] + (symbol != predicted)))
        row = next_row
    return row[-1]


def reference_errors(reference, hypothesis):
    """Casefold/NFC punctuation-insensitive scores; accents remain meaningful."""
    if not isinstance(reference, str) or not isinstance(hypothesis, str) or max(len(reference), len(hypothesis)) > 10000:
        raise ValueError("Invalid ASR reference text")
    def normalize(value):
        value = unicodedata.normalize("NFC", value).casefold()
        return " ".join(re.findall(r"\w+", value, flags=re.UNICODE))
    expected, actual = normalize(reference), normalize(hypothesis)
    if not expected:
        raise ValueError("ASR benchmark requires a nonempty independent reference")
    words = expected.split()
    return {"word_error_rate": _distance(words, actual.split()) / len(words),
            "character_error_rate": _distance(expected, actual) / len(expected),
            "normalization": "NFC/casefold/word characters, accents retained",
            "reference_words": len(words), "reference_characters": len(expected)}
