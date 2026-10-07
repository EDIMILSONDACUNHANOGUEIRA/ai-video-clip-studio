"""Fixed optional local controls, grounded to original transcript indexes."""

from backend.schemas.editing import OwnedVisualAsset


def eligible_presets(profile):
    if profile.category == "unknown":
        return ()
    if profile.category in {"podcast", "interview", "educational", "tutorial", "news"}:
        return ("color_grade",)
    return ("color_grade", "vignette")


def lexical_visual_evidence(context):
    from workers.ai_editor.asset_agents import BrollAgent

    return {
        (item["topic"], item["segment_index"])
        for item in BrollAgent().suggest(context)["suggestions"]
    }


def validated_catalog(catalog, context):
    if not isinstance(catalog, (tuple, list)) or len(catalog) > 4:
        raise ValueError("Local catalog exceeds bounded selection")
    evidence, results, seen = lexical_visual_evidence(context), [], set()
    for item in catalog:
        asset = OwnedVisualAsset.model_validate(
            item.model_dump() if isinstance(item, OwnedVisualAsset) else item
        )
        if asset.artifact_id in seen or any(
            (asset.topic, index) not in evidence for index in asset.eligible_segment_indices
        ):
            raise ValueError("Catalog must match original lexical evidence")
        seen.add(asset.artifact_id)
        results.append(asset)
    return tuple(results)


def autonomous_interval(context, index, retained_us, asset_duration_us=None):
    if type(index) is not int or not 0 <= index < len(context.segments):
        raise ValueError("Unknown autonomous evidence segment")
    segment = context.segments[index]
    start = max(context.start_us, segment.start_us)
    duration = min(2_000_000, retained_us // 4)
    if asset_duration_us is not None:
        duration = min(duration, asset_duration_us)
    end = min(context.end_us, segment.end_us, start + duration)
    if end - start < 500_000:
        raise ValueError("Autonomous evidence window is too short")
    return start, end


def validate_autonomous_decision(decision, context, options, profile, retained_us):
    action = decision.action
    if action.type not in {"creative_preset", "visual_asset"}:
        return
    if action.origin != "local_llm" or len(action.evidence_refs) != 1:
        raise ValueError("Autonomous controls require one original segment")
    ref = action.evidence_refs[0]
    if not ref.startswith("segment:"):
        raise ValueError("Autonomous controls require segment evidence")
    index = int(ref.split(":")[1])
    asset_duration = None
    if action.type == "creative_preset":
        if not options.creative_presets or action.name not in eligible_presets(profile):
            raise ValueError("Preset is disabled or outside category policy")
        if action.strength != 0.15:
            raise ValueError("Autonomous preset strength is fixed")
    else:
        if not options.local_visual_assets or (action.topic, index) not in lexical_visual_evidence(
            context
        ):
            raise ValueError("Visual selection lacks matching local transcript evidence")
        asset_duration = action.asset_duration_us
    if (decision.start_us, decision.end_us) != autonomous_interval(
        context, index, retained_us, asset_duration
    ):
        raise ValueError("Autonomous times differ from canonical bounded segment")


def autonomous_control(decision):
    action = decision.action
    common = {"start_us": decision.start_us, "end_us": decision.end_us}
    if action.type == "creative_preset":
        return {
            **common,
            "name": action.name,
            "strength": 0.15,
            "reason": "Preset local limitado, escolhido pela IA a partir de trecho transcrito.",
        }
    if action.type == "visual_asset":
        return {**common, "artifact_id": action.artifact_id}
    raise ValueError("Unknown autonomous control")
