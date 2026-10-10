"""Grounded, bounded proposals. No execution or destructive speech cuts."""

from backend.schemas.editing import (
    CaptionAction,
    CaptionEmphasisAction,
    CreativePresetAction,
    EditingContext,
    EditingDecision,
    EditingOptions,
    EditingProfile,
    EditingSuggestions,
    PauseRemovalAction,
    SoundEffectAction,
    SuggestedCreativePreset,
    SuggestedEmphasis,
    SuggestedVisualAsset,
    SuggestedZoom,
    TransitionAction,
    VisualAssetAction,
    ZoomAction,
)
from workers.ai_editor.autonomy import autonomous_interval, eligible_presets, validated_catalog
from workers.ai_editor.category_detector import intersects, normalized_text
from workers.ai_editor.context import transcript_for_pacing
from workers.pacing.edl import plan_silence_edits

EMPHASIS_WORDS = frozenset(
    {
        "atencao",
        "importante",
        "principal",
        "essencial",
        "lembre",
        "python",
        "sql",
        "conceito",
        "passo",
        "objetivo",
        "persista",
        "believe",
        "important",
        "remember",
    }
)


def aligned_word(context, segment_index, word_index):
    if not 0 <= segment_index < len(context.segments):
        raise ValueError("Unknown evidence segment")
    segment = context.segments[segment_index]
    if not 0 <= word_index < len(segment.words):
        raise ValueError("Unknown evidence word")
    word = segment.words[word_index]
    if (
        word.timestamp_source != "asr_word"
        or word.start_us is None
        or word.end_us is None
        or not context.start_us <= word.start_us < word.end_us <= context.end_us
        or not word.text.strip()
    ):
        raise ValueError("Emphasis requires an existing fully aligned ASR word")
    return word


class EditingRulesEngine:
    smart_zoom_report = None

    def plan(
        self, context: EditingContext, options: EditingOptions, profile: EditingProfile, visual=None
    ):
        decisions, warnings = [], []
        visible = [
            (index, item)
            for index, item in enumerate(context.segments)
            if intersects(item, context)
        ]
        if options.captions and visible:
            decisions.append(
                EditingDecision(
                    start_us=context.start_us,
                    end_us=context.end_us,
                    action=CaptionAction(
                        style=profile.caption_style,
                        font_size=profile.font_size,
                        max_words=profile.max_words,
                        reason="Legenda do texto transcrito, com estilo legível do perfil selecionado.",
                        evidence_refs=[f"segment:{visible[0][0]}"],
                    ),
                )
            )
        emphasis_count, last_zoom = 0, -profile.zoom_interval_us
        for index, segment in visible:
            keyword = False
            for word_index, word in enumerate(segment.words):
                if normalized_text(word.text) not in EMPHASIS_WORDS:
                    continue
                try:
                    aligned_word(context, index, word_index)
                except ValueError:
                    warnings.append("WORD_ALIGNMENT_UNAVAILABLE")
                    continue
                keyword = True
                if options.captions and options.caption_emphasis and emphasis_count < 24:
                    decisions.append(
                        EditingDecision(
                            start_us=word.start_us,
                            end_us=word.end_us,
                            action=CaptionEmphasisAction(
                                words=[word.text.strip()],
                                evidence_refs=[f"word:{index}:{word_index}"],
                                reason="Palavra-chave existente na transcrição e alinhada pelo Whisper.",
                            ),
                        )
                    )
                    emphasis_count += 1
            start, end = (
                max(context.start_us, segment.start_us),
                min(context.end_us, segment.end_us),
            )
            if (
                options.zoom
                and not options.smart_zoom
                and (keyword or index in context.key_segment_indices)
                and start - last_zoom >= profile.zoom_interval_us
            ):
                decisions.append(
                    EditingDecision(
                        start_us=start,
                        end_us=min(end, start + 2_400_000),
                        action=ZoomAction(
                            scale=profile.max_zoom_scale,
                            evidence_refs=[f"segment:{index}"],
                            reason="Trecho com palavra-chave alinhada ou momento explicitamente marcado; zoom limitado pelo perfil.",
                        ),
                    )
                )
                last_zoom = start
        if options.zoom and options.smart_zoom:
            from workers.ai_editor.smart_zoom import SmartZoomPlanner

            zooms, self.smart_zoom_report = SmartZoomPlanner().plan(
                context, profile, visual, EMPHASIS_WORDS
            )
            decisions.extend(zooms)
        if options.moment_editing is not None and options.moment_editing.punch_in and options.zoom:
            # Additional opt-in anchors use measured PCM, including gameplay without keywords.
            import statistics

            bins = context.audio.bins if context.audio and context.audio.available else []
            visible_bins = [
                b for b in bins if context.start_us <= b.start_us < b.end_us <= context.end_us
            ]
            active = [b.rms for b in visible_bins if b.rms > 0.015]
            threshold = max(0.08, statistics.median(active) * 1.9) if active else 1.0
            selected = []
            for item in sorted(visible_bins, key=lambda b: (-b.rms, b.start_us)):
                if item.rms < threshold or len(selected) >= 3:
                    break
                start, end = item.start_us, min(context.end_us, item.start_us + 1_200_000)
                if end - start < 300_000 or any(
                    abs(start - a) < profile.zoom_interval_us for a in selected
                ):
                    continue
                selected.append(start)
                decisions.append(
                    EditingDecision(
                        start_us=start,
                        end_us=end,
                        action=ZoomAction(
                            scale=profile.max_zoom_scale,
                            evidence_refs=[f"audio:{item.start_us}:{item.end_us}"],
                            reason="Pico de energia PCM medido; zoom de ênfase solicitado, limitado pelo perfil. Não identifica emoção ou ação do jogo.",
                        ),
                    )
                )
        if options.transitions:
            previous = context.start_us - 3_000_000
            for index, scene in enumerate(context.scenes):
                boundary = scene.start_us
                if (
                    scene.change_score >= 0.45
                    and boundary - previous >= 3_000_000
                    and context.start_us + 150_000 <= boundary <= context.end_us - 150_000
                ):
                    decisions.append(
                        EditingDecision(
                            start_us=boundary - 100_000,
                            end_us=boundary + 100_000,
                            action=TransitionAction(
                                evidence_refs=[f"scene:{index}"],
                                reason="Transição discreta em mudança de cena medida; áudio e duração preservados.",
                            ),
                        )
                    )
                    previous = boundary
                    if sum(d.action.type == "transition" for d in decisions) >= 8:
                        break
        if options.remove_pauses:
            from workers.ai_editor.specialized import PacingAgent

            pauses, pause_warnings = PacingAgent().plan(context, profile)
            decisions.extend(pauses)
            warnings.extend(pause_warnings)
        # Pauses and zoom budgets must be settled before optional sound accents.
        return self.merge_suggestions([], decisions, context, options, profile), sorted(
            set(warnings)
        )

    def _pause_decisions(self, context, profile):
        if profile.preserve_pauses:
            return [], ["NARRATIVE_PAUSES_PRESERVED"]
        if not context.audio or not context.audio.available:
            return [], ["AUDIO_MEASUREMENTS_REQUIRED"]
        result = plan_silence_edits(
            {
                "available": True,
                "bins": [item.model_dump() for item in context.audio.bins],
                "suggestions": [
                    {**item.model_dump(), "kind": "LOW_ENERGY_PAUSE"}
                    for item in context.audio.pauses
                ],
            },
            transcript_for_pacing(context),
            start_us=context.start_us,
            end_us=context.end_us,
            min_silence_us=profile.min_pause_us,
            padding_us=profile.padding_us,
        )
        decisions, warnings = [], list(result["warnings"])
        for item in result["removed_intervals"]:
            start, end = item["start_us"], item["end_us"]
            if any(
                start < pause.end_us and end > pause.start_us for pause in context.dramatic_pauses
            ):
                warnings.append("DRAMATIC_PAUSE_PRESERVED")
                continue
            if any(
                scene.change_score >= 0.45 and start - 300_000 <= scene.start_us <= end + 300_000
                for scene in context.scenes
            ):
                warnings.append("SCENE_BOUNDARY_PAUSE_PRESERVED")
                continue
            decisions.append(
                EditingDecision(
                    start_us=start,
                    end_us=end,
                    action=PauseRemovalAction(
                        reason="Pausa de baixa energia medida, protegida contra fala, narrativa e mudança forte de cena; revisar antes de aplicar.",
                        evidence_refs=[f"audio:{start}:{end}"],
                    ),
                )
            )
        return decisions, warnings

    def suggestions(self, response: EditingSuggestions, context, options, profile, catalog=()):
        """Atomic grounding; reject the whole response if any suggestion is unsafe."""
        decisions = []
        assets = {item.artifact_id: item for item in validated_catalog(catalog, context)}
        base, _ = self.plan(context, options, profile)
        pauses = [item for item in base if isinstance(item.action, PauseRemovalAction)]
        retained_us = (
            context.end_us - context.start_us - sum(item.end_us - item.start_us for item in pauses)
        )
        autonomous_types = set()
        for suggestion in response.suggestions:
            index = suggestion.segment_index
            if not 0 <= index < len(context.segments) or not intersects(
                context.segments[index], context
            ):
                raise ValueError("Unknown evidence segment")
            if isinstance(suggestion, SuggestedEmphasis):
                if not options.captions or not options.caption_emphasis:
                    raise ValueError("Caption emphasis is disabled")
                word = aligned_word(context, index, suggestion.word_index)
                decisions.append(
                    EditingDecision(
                        start_us=word.start_us,
                        end_us=word.end_us,
                        action=CaptionEmphasisAction(
                            words=[word.text.strip()],
                            evidence_refs=[f"word:{index}:{suggestion.word_index}"],
                            origin="local_llm",
                            model_reason=suggestion.reason,
                            reason="Modelo local sugeriu destacar esta palavra existente e alinhada; julgamento editorial subjetivo.",
                        ),
                    )
                )
            elif isinstance(suggestion, SuggestedZoom):
                if not options.zoom or suggestion.scale > profile.max_zoom_scale:
                    raise ValueError("Zoom exceeds enabled profile")
                segment = context.segments[index]
                start, end = (
                    max(context.start_us, segment.start_us),
                    min(context.end_us, segment.end_us),
                )
                decisions.append(
                    EditingDecision(
                        start_us=start,
                        end_us=min(end, start + 2_400_000),
                        action=ZoomAction(
                            scale=suggestion.scale,
                            evidence_refs=[f"segment:{index}"],
                            origin="local_llm",
                            model_reason=suggestion.reason,
                            reason="Modelo local sugeriu ênfase visual neste trecho existente; julgamento subjetivo limitado pelo perfil.",
                        ),
                    )
                )
            elif isinstance(suggestion, (SuggestedCreativePreset, SuggestedVisualAsset)):
                if suggestion.type in autonomous_types:
                    raise ValueError("Only one autonomous selection per kind is allowed")
                autonomous_types.add(suggestion.type)
                if isinstance(suggestion, SuggestedCreativePreset):
                    if not options.creative_presets or suggestion.name not in eligible_presets(
                        profile
                    ):
                        raise ValueError("Preset exceeds enabled category policy")
                    start, end = autonomous_interval(context, index, retained_us)
                    action = CreativePresetAction(
                        name=suggestion.name,
                        evidence_refs=[f"segment:{index}"],
                        model_reason=suggestion.reason,
                        reason="Modelo local escolheu preset suave para este trecho existente; intensidade e duração limitadas pelo servidor.",
                    )
                else:
                    asset = assets.get(suggestion.artifact_id)
                    if (
                        not options.local_visual_assets
                        or asset is None
                        or index not in asset.eligible_segment_indices
                    ):
                        raise ValueError("Visual asset is not an eligible owned catalog selection")
                    start, end = autonomous_interval(context, index, retained_us, asset.duration_us)
                    action = VisualAssetAction(
                        artifact_id=asset.artifact_id,
                        sha256=asset.sha256,
                        kind=asset.kind,
                        topic=asset.topic,
                        asset_duration_us=asset.duration_us,
                        evidence_refs=[f"segment:{index}"],
                        model_reason=suggestion.reason,
                        reason="Modelo local escolheu recurso próprio cujo tópico coincide com o trecho; o conteúdo visual precisa de revisão humana.",
                    )
                if any(start < pause.end_us and end > pause.start_us for pause in pauses):
                    raise ValueError("Autonomous selection overlaps a removed pause")
                decisions.append(EditingDecision(start_us=start, end_us=end, action=action))
            else:
                raise ValueError("Unsupported structured suggestion")
        return decisions

    def canonical_sound_effects(self, decisions, context, profile):
        """Derive optional accents from retained zooms; models never choose sound assets."""
        maximum = 1 if profile.sfx_frequency == "rare" else 3
        pauses = [item for item in decisions if isinstance(item.action, PauseRemovalAction)]
        sounds = []
        # Preserve existing rule accents before adding model-driven opportunities.
        zooms = sorted(
            (item for item in decisions if isinstance(item.action, ZoomAction)),
            key=lambda item: (item.action.origin != "rules", item.start_us, item.end_us),
        )
        for zoom in zooms:
            end = min(context.end_us, zoom.start_us + 250_000)
            if (
                len(sounds) >= maximum
                or not context.start_us <= zoom.start_us < end <= context.end_us
                or any(abs(zoom.start_us - sound.start_us) < 5_000_000 for sound in sounds)
                or any(zoom.start_us < pause.end_us and end > pause.start_us for pause in pauses)
            ):
                continue
            sounds.append(
                EditingDecision(
                    start_us=zoom.start_us,
                    end_us=end,
                    action=SoundEffectAction(
                        evidence_refs=list(zoom.action.evidence_refs),
                        reason="Acento sonoro local opcional no momento de ênfase; depende de arquivo autorizado.",
                    ),
                )
            )
        return sorted(sounds, key=lambda item: item.start_us)

    def merge_suggestions(self, timeline, additions, context, options, profile):
        """Apply shared zoom budgets before deriving any optional sound dependency."""
        retained = self.bound([*timeline, *additions], profile)
        if not options.sound_effects or not options.zoom:
            return [item for item in retained if not isinstance(item.action, SoundEffectAction)]
        sounds = self.canonical_sound_effects(retained, context, profile)
        return self.bound(
            [
                *(item for item in retained if not isinstance(item.action, SoundEffectAction)),
                *sounds,
            ],
            profile,
        )

    def bound(self, decisions, profile):
        """One budget across deterministic and LLM proposals; rules win ties."""
        result, seen, last_zoom, zoom_end, zoom_count, emphasis_count = [], set(), None, 0, 0, 0
        pauses = [item for item in decisions if isinstance(item.action, PauseRemovalAction)]
        for item in sorted(
            decisions,
            key=lambda d: (d.start_us, d.action.origin != "rules", d.action.type, d.end_us),
        ):
            signature = (item.start_us, item.end_us, item.action.type)
            if signature in seen:
                continue
            if isinstance(
                item.action,
                (
                    ZoomAction,
                    CaptionEmphasisAction,
                    TransitionAction,
                    SoundEffectAction,
                    CreativePresetAction,
                    VisualAssetAction,
                ),
            ) and any(
                item.start_us < pause.end_us and item.end_us > pause.start_us for pause in pauses
            ):
                continue
            if isinstance(item.action, ZoomAction):
                if (
                    zoom_count >= 12
                    or item.start_us < zoom_end
                    or (
                        last_zoom is not None
                        and item.start_us - last_zoom < profile.zoom_interval_us
                    )
                ):
                    continue
                last_zoom, zoom_end = item.start_us, item.end_us
                zoom_count += 1
            if isinstance(item.action, CaptionEmphasisAction):
                if emphasis_count >= 24:
                    continue
                emphasis_count += 1
            result.append(item)
            seen.add(signature)
        return result
