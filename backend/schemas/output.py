from typing import Literal

OutputFormat = Literal["9:16", "4:5", "1:1", "16:9"]
OUTPUT_SIZES = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080), "16:9": (1920, 1080)}


def output_size(format=None):
    if format is None:
        return OUTPUT_SIZES["9:16"]
    if not isinstance(format, str) or format not in OUTPUT_SIZES:
        raise ValueError("Invalid output format")
    return OUTPUT_SIZES[format]


def validate_canvas(canvas):
    if not isinstance(canvas, tuple) or any(type(value) is not int for value in canvas) or canvas not in OUTPUT_SIZES.values():
        raise ValueError("Invalid output canvas")
    return canvas
