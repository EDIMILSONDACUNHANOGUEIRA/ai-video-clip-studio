"""Bounded edit decisions and caption projection; source timestamps stay immutable."""

from __future__ import annotations

from workers.captions.renderer import _items
from workers.rendering.media import MediaError


def edit_decision_list(start_us: int, end_us: int, keep_intervals: list[dict] | None) -> dict:
    """Validate source intervals and assign exact, continuous output spans."""
    intervals = (
        [{"start_us": start_us, "end_us": end_us}] if keep_intervals is None else keep_intervals
    )
    if not isinstance(intervals, list) or not 1 <= len(intervals) <= 64:
        raise MediaError("clip_edl_invalid", "A lista de cortes é inválida ou excede 64 trechos.")
    output, previous_end, result = 0, start_us, []
    for interval in intervals:
        if not isinstance(interval, dict) or set(interval) != {"start_us", "end_us"}:
            raise MediaError("clip_edl_invalid", "A lista de cortes contém um trecho inválido.")
        start, end = interval["start_us"], interval["end_us"]
        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or not start_us <= previous_end <= start < end <= end_us
        ):
            raise MediaError(
                "clip_edl_invalid",
                "Os cortes precisam ser ordenados, disjuntos e internos ao clipe.",
            )
        duration = end - start
        result.append(
            {
                "source_start_us": start,
                "source_end_us": end,
                "output_start_us": output,
                "output_end_us": output + duration,
            }
        )
        output, previous_end = output + duration, end
    return {
        "version": "edl-v1",
        "source_start_us": start_us,
        "source_end_us": end_us,
        "output_duration_us": output,
        "intervals": result,
    }


def project_captions(
    edl: dict, words: list[dict] | None, segments: list[dict] | None
) -> tuple[list[dict], list[dict], list[str]]:
    """Intersect existing real/segment intervals, never estimate word alignment."""
    origin, end = edl["source_start_us"], edl["source_end_us"]
    source_words = _items(words, origin, end)
    source_segments = _items(segments, origin, end)
    warnings: set[str] = set()

    def project(items: list[dict], *, segment: bool) -> list[dict]:
        result = []
        for span in edl["intervals"]:
            start, stop = span["source_start_us"] - origin, span["source_end_us"] - origin
            for item in items:
                a, b = max(start, item["start_us"]), min(stop, item["end_us"])
                if a >= b:
                    continue
                if a != item["start_us"] or b != item["end_us"]:
                    warnings.add(
                        "EDL_SEGMENT_PARTIAL_TEXT_UNALIGNED"
                        if segment
                        else "EDL_WORD_BOUNDARY_CLIPPED"
                    )
                result.append(
                    {
                        **item,
                        "start_us": span["output_start_us"] + a - start,
                        "end_us": span["output_start_us"] + b - start,
                    }
                )
        if len(result) > 5000:
            raise MediaError(
                "caption_invalid", "A projeção das legendas excede o limite permitido."
            )
        return sorted(result, key=lambda item: item["start_us"])

    return (
        project(source_words, segment=False),
        project(source_segments, segment=True),
        sorted(warnings),
    )


def project_times(edl: dict, items: list[dict]) -> list[dict]:
    """Map sampled instants into output time; samples inside removed spans are dropped."""
    result = []
    for item in items:
        for span in edl["intervals"]:
            if span["source_start_us"] <= item["time_us"] < span["source_end_us"]:
                offset = item["time_us"] - span["source_start_us"]
                result.append({**item, "time_us": span["output_start_us"] + offset})
                break
    return sorted(result, key=lambda item: item["time_us"])


def project_turns(edl: dict, turns: list[dict]) -> list[dict]:
    """Intersect speaker turns with retained spans, keeping their anonymous label."""
    result = []
    for span in edl["intervals"]:
        for turn in turns:
            a = max(span["source_start_us"], turn["start_us"])
            b = min(span["source_end_us"], turn["end_us"])
            if a < b:
                result.append(
                    {
                        "start_us": span["output_start_us"] + a - span["source_start_us"],
                        "end_us": span["output_start_us"] + b - span["source_start_us"],
                        "speaker": turn["speaker"],
                    }
                )
    return sorted(result, key=lambda item: item["start_us"])[:1000]
