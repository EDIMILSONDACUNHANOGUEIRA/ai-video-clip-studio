"""Original fixed FFmpeg presets; availability is explicit, never dynamic code."""

from types import MappingProxyType

from backend.schemas.effects import CreativeEffect, CreativeTimeline
from workers.ai_editor.registry import project_interval

ALL_EFFECTS = (
    "zoom",
    "blur",
    "glow",
    "vignette",
    "grain",
    "light_leak",
    "film_burn",
    "shake",
    "glitch",
    "chromatic_aberration",
    "picture_in_picture",
    "particles",
    "smoke",
    "dust",
    "sparks",
    "transition",
    "lut",
    "color_grade",
    "text_animation",
    "callout",
)


class EffectsRegistry:
    version = "effects-registry-v2"
    supported = ("blur", "vignette", "grain", "color_grade", "chromatic_aberration", "callout")
    catalog = MappingProxyType(
        {
            name: (
                "creative_preset"
                if name
                in {"blur", "vignette", "grain", "color_grade", "chromatic_aberration", "callout"}
                else "existing_editor_tool"
                if name in {"zoom", "transition", "text_animation"}
                else "requires_asset_or_benchmark"
            )
            for name in ALL_EFFECTS
        }
    )

    def compile(self, effects, edl):
        items = []
        for raw in effects:
            effect = CreativeEffect.model_validate(raw)
            intervals = project_interval(edl, effect.start_us, effect.end_us)
            if (
                len(intervals) != 1
                or intervals[0][1] - intervals[0][0] != effect.end_us - effect.start_us
            ):
                raise ValueError("Effect overlaps removed pause or leaves source")
            a, b = intervals[0]
            items.append(effect.model_copy(update={"start_us": a, "end_us": b}).model_dump())
        return CreativeTimeline(
            duration_us=edl["output_duration_us"], items=sorted(items, key=lambda x: x["start_us"])
        )

    def filter(self, timeline, duration_us):
        if timeline is None:
            return ""
        timeline = CreativeTimeline.model_validate(
            timeline.model_dump() if isinstance(timeline, CreativeTimeline) else timeline
        )
        if timeline.duration_us != duration_us:
            raise ValueError("Creative output duration mismatch")
        filters = []
        for e in timeline.items:
            enabled = f"enable='gte(t,{e.start_us / 1e6:.6f})*lt(t,{e.end_us / 1e6:.6f})'"
            strength = e.strength
            if e.name == "blur":
                filters.append(f"gblur=sigma={strength * 6:.6f}:{enabled}")
            elif e.name == "vignette":
                filters.append(f"vignette=angle={0.2 + strength * 0.4:.6f}:{enabled}")
            elif e.name == "grain":
                filters.append(f"noise=alls={round(strength * 10)}:allf=t+u:{enabled}")
            elif e.name == "color_grade":
                filters.append(
                    f"eq=contrast={1 + strength * 0.08:.6f}:brightness={strength * 0.02:.6f}:saturation={1 + strength * 0.06:.6f}:{enabled}"
                )
            elif e.name == "chromatic_aberration":
                filters.append(
                    f"rgbashift=rh={max(1, round(strength * 4))}:bh={-max(1, round(strength * 4))}:edge=smear:{enabled}"
                )
            elif e.name == "callout":
                region = e.region
                # The schema guarantees a region; all expressions below are fixed.
                if region is None:
                    raise ValueError("Missing callout region")
                middle = e.start_us + min(250_000, (e.end_us - e.start_us) // 2)
                box = (
                    f"drawbox=x=iw*{region.x:.6f}:y=ih*{region.y:.6f}:"
                    f"w=iw*{region.width:.6f}:h=ih*{region.height:.6f}:"
                    f"color=0xBAF56A@{0.6 + strength * 0.6:.6f}"
                )
                for start, end, thickness in ((e.start_us, middle, 6), (middle, e.end_us, 3)):
                    filters.append(
                        f"{box}:t={thickness}:enable='gte(t,{start / 1e6:.6f})*lt(t,{end / 1e6:.6f})'"
                    )
        return "".join(f + "," for f in filters)


class EffectsAgent:
    def compile(self, effects, edl):
        return EffectsRegistry().compile(effects, edl)


class MotionAgent:
    def assess(self, plan, creative_effects=()):
        return {
            "zooms": sum(d.action.type == "zoom" for d in plan.timeline),
            "animated_captions": plan.profile.caption_style in {"Dynamic", "Karaoke", "Hormozi", "Neon", "Impacto", "Caixa"},
            "generated_motion_graphics": False,
            "manual_callouts": sum(e["name"] == "callout" for e in creative_effects),
            "semantic_tracking": False,
        }


class ColorAgent:
    def assess(self, understanding):
        frames = understanding.visual.frames
        brightness = sum(f.brightness for f in frames) / len(frames) if frames else None
        return {
            "sampled_brightness": brightness,
            "automatic_grade_applied": False,
            "recommendation": "review_exposure"
            if brightness is not None and (brightness < 0.08 or brightness > 0.92)
            else "preserve",
            "white_balance_measured": False,
        }


class TransitionAgent:
    def assess(self, plan):
        return {
            "count": sum(d.action.type == "transition" for d in plan.timeline),
            "method": "measured_scene_boundaries",
            "random_transitions": False,
        }
