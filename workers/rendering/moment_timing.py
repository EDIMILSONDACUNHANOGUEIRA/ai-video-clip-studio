"""Pure moment timing shared by API validation and worker rendering.

This module must not import a renderer, decoder or model adapter: the API uses
the same temporal contract without installing worker-only media dependencies.
"""

from backend.schemas.moments import MomentTimeline


def temporal_map(timeline):
    timeline = MomentTimeline.model_validate(
        timeline.model_dump() if hasattr(timeline, "model_dump") else timeline
    )
    effects = sorted(
        (e for e in timeline.items if e.name in {"slow_replay", "speed_ramp", "freeze_text"}),
        key=lambda e: e.start_us,
    )
    spans, cursor, output = [], 0, 0

    def span(a, b, rate=1.0, *, freeze=False, replay=False):
        nonlocal output
        if a >= b:
            return
        length = round((b - a) / rate)
        spans.append(
            {
                "base_start_us": a,
                "base_end_us": b,
                "output_start_us": output,
                "output_end_us": output + length,
                "rate": rate,
                "freeze": freeze,
                "replay": replay,
            }
        )
        output += length

    for effect in effects:
        a, b = effect.start_us, effect.end_us
        span(cursor, a)
        if effect.name == "slow_replay":
            span(a, b)
            span(a, b, 0.5, replay=True)
        elif effect.name == "speed_ramp":
            middle = (a + b) // 2
            span(a, middle, 1.5)
            span(middle, b, 0.75)
        else:
            span(a, b, freeze=True)
        cursor = b
    span(cursor, timeline.duration_us)
    loop = next((e for e in timeline.items if e.name == "loop"), None)
    if loop:
        span(loop.start_us, loop.end_us, replay=True)
    return {
        "version": "moment-time-map-v1",
        "base_duration_us": timeline.duration_us,
        "output_duration_us": output,
        "spans": spans,
    }


def project_output_intervals(mapping, a, b):
    result = []
    for span in mapping["spans"]:
        left, right = max(a, span["base_start_us"]), min(b, span["base_end_us"])
        if left < right:
            result.append(
                (
                    span["output_start_us"] + round((left - span["base_start_us"]) / span["rate"]),
                    span["output_start_us"] + round((right - span["base_start_us"]) / span["rate"]),
                )
            )
    return result
