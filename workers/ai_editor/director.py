"""Pure editorial orchestration with local-only, atomic LLM fallback."""

import json
import math
import re
import time

from backend.schemas.editing import (
    AudioPolicy,
    EditDecisionList,
    EditingContext,
    EditingOptions,
    EditingSuggestions,
    PlanEvidence,
)
from workers.ai_editor.autonomy import eligible_presets, validated_catalog
from workers.ai_editor.category_detector import CategoryDetector
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.rules import EditingRulesEngine
from workers.llm import LLMError, LLMProvider, OllamaProvider, OpenAICompatibleProvider
from workers.llm.schema import MAX_CONTEXT_BYTES, MAX_RESPONSE_BYTES


def _evidence(context, decisions):
    refs = dict.fromkeys(ref for item in decisions for ref in item.action.evidence_refs)
    result = []
    for ref in refs:
        parts = ref.split(":")
        if parts[0] == "segment":
            item = context.segments[int(parts[1])]
            result.append(PlanEvidence(ref=ref, start_us=item.start_us, end_us=item.end_us))
        elif parts[0] == "word":
            item = context.segments[int(parts[1])].words[int(parts[2])]
            result.append(
                PlanEvidence(
                    ref=ref, start_us=item.start_us, end_us=item.end_us, text=item.text.strip()
                )
            )
        elif parts[0] == "scene":
            item = context.scenes[int(parts[1])]
            result.append(PlanEvidence(ref=ref, start_us=item.start_us, end_us=item.end_us))
        else:
            result.append(PlanEvidence(ref=ref, start_us=int(parts[1]), end_us=int(parts[2])))
    return result


class AIEditingDirector:
    def __init__(
        self, *, enabled=True, provider: LLMProvider | None = None, model="", timeout_seconds=15
    ):
        if (
            type(enabled) is not bool
            or isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 180
        ):
            raise ValueError("Invalid director configuration")
        self.enabled, self.provider, self.model, self.timeout_seconds = (
            enabled,
            provider,
            model,
            timeout_seconds,
        )
        self.detector, self.rules = CategoryDetector(), EditingRulesEngine()
        self._configuration_error = None

    @classmethod
    def from_settings(cls, settings):
        provider = None
        configuration_error = None
        try:
            if settings.ai_editor_enabled:
                if (
                    getattr(settings, "director_ollama_enabled", False)
                    or settings.llm_provider == "ollama"
                ):
                    provider = OllamaProvider(
                        settings.ollama_url,
                        output_tokens=getattr(settings, "director_output_tokens", 256),
                        cpu_threads=getattr(settings, "director_cpu_threads", 2),
                    )
                elif settings.llm_provider == "openai_compatible":
                    provider = OpenAICompatibleProvider(settings.llm_base_url)
        except LLMError:
            configuration_error = "LLM_CONFIGURATION_INVALID"
        director = cls(
            enabled=settings.ai_editor_enabled,
            timeout_seconds=getattr(settings, "director_timeout_seconds", 120),
            provider=provider,
            model=getattr(settings, "director_ollama_model", "")
            if getattr(settings, "director_ollama_enabled", False)
            else settings.llm_model,
        )
        director._configuration_error = configuration_error
        return director

    def plan(
        self,
        context: EditingContext,
        options: EditingOptions | None = None,
        *,
        understanding=None,
        images=(),
        visual_catalog=(),
    ) -> EditDecisionList:
        # Revalidate copies, including model_construct or mutable nested collections.
        context = EditingContext.model_validate(context.model_dump())
        options = EditingOptions.model_validate((options or EditingOptions()).model_dump())
        catalog = validated_catalog(visual_catalog, context)
        if catalog and not options.local_visual_assets:
            raise ValueError("Local visual selection is disabled")
        category = self.detector.detect(context, manual_category=options.category)
        profile = editing_profile(category.category, options.intensity)
        timeline, warnings = (
            self.rules.plan(
                context, options, profile,
                visual=understanding.visual if understanding is not None else None,
            )
            if self.enabled
            else ([], ["AI_EDITOR_DISABLED"])
        )
        if options.intensity == "high_energy" and category.category not in {
            "gameplay",
            "vlog",
            "motivational",
        }:
            warnings.append("HIGH_ENERGY_LIMITED_FOR_CATEGORY")
        status = "disabled"
        if self.enabled and self._configuration_error:
            status = "fallback"
            warnings.append(self._configuration_error)
        if self.enabled and self.provider is not None:
            status = "fallback"
            try:
                if getattr(self.provider, "is_local", False) is not True:
                    raise LLMError("LLM_EXTERNAL_DISABLED")
                request = self._request(
                    context,
                    options,
                    profile,
                    category,
                    understanding=understanding,
                    visual_catalog=catalog,
                )
                deadline = time.monotonic() + self.timeout_seconds
                generate = self.provider.generate_structured_output
                extra = {}
                if images and hasattr(self.provider, "generate_visual_structured_output"):
                    generate = self.provider.generate_visual_structured_output
                    extra = {"images": images}
                response = generate(
                    request,
                    schema=EditingSuggestions,
                    model=self.model,
                    timeout_seconds=self.timeout_seconds,
                    **extra,
                )
                if time.monotonic() >= deadline:
                    raise LLMError("LLM_TIMEOUT")
                if isinstance(response, EditingSuggestions):
                    response = response.model_dump_json()
                elif not isinstance(response, (str, bytes)):
                    response = json.dumps(response, ensure_ascii=False, allow_nan=False)
                size = len(response.encode("utf-8")) if isinstance(response, str) else len(response)
                if size > MAX_RESPONSE_BYTES:
                    raise LLMError("LLM_RESPONSE_LIMIT")
                validated = EditingSuggestions.model_validate_json(response)
                additions = self.rules.suggestions(validated, context, options, profile, catalog)
                proposed = self.rules.merge_suggestions(
                    timeline, additions, context, options, profile
                )
                # Validate the complete candidate before replacing deterministic decisions.
                self._document(context, category, profile, proposed, "applied", warnings)
                timeline, status = proposed, "applied"
            except LLMError as exc:
                code = (
                    exc.code
                    if isinstance(exc.code, str) and re.fullmatch(r"LLM_[A-Z_]{1,50}", exc.code)
                    else "LLM_RESPONSE_INVALID"
                )
                warnings.append(code)
            except Exception:
                warnings.append("LLM_RESPONSE_INVALID")
        return self._document(context, category, profile, timeline, status, warnings)

    def _request(
        self, context, options, profile, category, *, understanding=None, visual_catalog=()
    ):
        request = {
            "category": category.category,
            "profile": profile.model_dump(),
            "options": options.model_dump(),
            "features": category.features.model_dump(),
            "missing_signals": category.missing_signals,
            "segments": [
                {
                    "segment_index": index,
                    "text": item.text,
                    "words": [
                        {
                            "word_index": wi,
                            "text": word.text,
                            "aligned": word.timestamp_source == "asr_word"
                            and word.start_us is not None
                            and word.end_us is not None
                            and context.start_us <= word.start_us < word.end_us <= context.end_us,
                        }
                        for wi, word in enumerate(item.words)
                    ],
                }
                for index, item in enumerate(context.segments)
                if item.start_us < context.end_us and item.end_us > context.start_us
            ],
            "scenes": [
                item.model_dump()
                for item in context.scenes
                if item.start_us < context.end_us and item.end_us > context.start_us
            ],
        }
        request["response_budget"] = {"max_suggestions": 2, "max_reason_characters": 80}
        if options.creative_presets:
            request["creative_presets"] = list(eligible_presets(profile))
        if options.local_visual_assets:
            request["visual_catalog"] = [
                item.model_dump(exclude={"sha256", "duration_us"})
                for item in validated_catalog(visual_catalog, context)
            ]
        if understanding is not None:
            from backend.schemas.understanding import VideoUnderstanding

            understanding = VideoUnderstanding.model_validate(understanding.model_dump())
            if any(
                getattr(context, k) != getattr(understanding, k)
                for k in ("video_id", "start_us", "end_us")
            ):
                raise LLMError("LLM_CONTEXT_INVALID")
            # Keep the canonical evidence intact in the saved plan. Transport does
            # not need storage identity, frame hashes or an identical category twice.
            summary = understanding.model_dump(
                mode="json",
                exclude_none=True,
                exclude={
                    "video_id": True,
                    "version": True,
                    "visual": {
                        "version": True,
                        "frames": {"__all__": {"sha256": True, "landmarks": {
                            "model_hashes": True, "version": True, "time_us": True,
                        }}},
                        "semantic": {"model_sha256": True},
                    },
                    "semantic_catalog": {"__all__": {"model_sha256": True}},
                },
            )
            for frame in summary.get("visual", {}).get("frames", []):
                for box in frame.get("landmarks", {}).get("boxes", []):
                    for axis in ("x", "y", "width", "height", "confidence"):
                        if box.get(axis) is not None:
                            box[axis] = round(box[axis], 4)
            category_document = understanding.category.model_dump(mode="json")
            for key, value in (
                ("category", request["category"]),
                ("features", request["features"]),
                ("missing_signals", request["missing_signals"]),
            ):
                if category_document.get(key) == value:
                    summary["category"].pop(key)
            request["understanding"] = summary
        if (
            len(json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            > MAX_CONTEXT_BYTES
        ):
            raise LLMError("LLM_CONTEXT_LIMIT")
        return request

    def _document(self, context, category, profile, timeline, status, warnings):
        rms = category.features.mean_rms
        return EditDecisionList(
            video_id=context.video_id,
            clip_id=context.clip_id,
            source_duration_us=context.source_duration_us,
            start_us=context.start_us,
            end_us=context.end_us,
            category=category,
            profile=profile,
            audio_policy=AudioPolicy(
                music_volume=profile.music_volume,
                measured_rms=rms,
                normalization="not_assessed"
                if rms is None
                else "consider_normalization"
                if 0 < rms < 0.03
                else "preserve",
            ),
            timeline=timeline,
            evidence=_evidence(context, timeline),
            llm_status=status,
            warnings=sorted(set(warnings)),
        )
