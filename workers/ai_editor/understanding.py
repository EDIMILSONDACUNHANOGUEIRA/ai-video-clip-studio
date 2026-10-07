"""Conservative source analysis; semantic labels are heuristics, never observations."""

import re
from collections import Counter

from backend.schemas.editing import EditingContext
from backend.schemas.understanding import (
    AudioSummary,
    NarrativeMoment,
    VideoUnderstanding,
    VisualContext,
)
from workers.ai_editor.category_detector import CategoryDetector


class VideoUnderstandingAgent:
    def analyze(self, context, *, visual=None, category=None):
        context = EditingContext.model_validate(context.model_dump())
        visual = VisualContext.model_validate((visual or VisualContext()).model_dump())
        segments = [
            (i, s)
            for i, s in enumerate(context.segments)
            if s.start_us < context.end_us and s.end_us > context.start_us
        ]
        tokens = re.findall(r"[a-záéíóúâêôãõç]{4,}", " ".join(s.text for _, s in segments).lower())
        stop = {
            "para",
            "como",
            "isso",
            "esta",
            "esse",
            "essa",
            "mais",
            "muito",
            "porque",
            "você",
            "voce",
            "aqui",
            "então",
            "entao",
            "with",
            "that",
            "this",
            "from",
            "have",
        }
        topics = [word for word, _ in Counter(t for t in tokens if t not in stop).most_common(8)]
        moments = []
        for n, (i, s) in enumerate(segments):
            role = (
                "opening"
                if n == 0
                else "conclusion"
                if n == len(segments) - 1
                else "example"
                if re.search(r"\b(exemplo|example)\b", s.text, re.I)
                else "key_phrase"
                if i in context.key_segment_indices
                else None
            )
            if role and len(moments) < 24:
                moments.append(
                    NarrativeMoment(
                        segment_index=i,
                        start_us=max(s.start_us, context.start_us),
                        end_us=min(s.end_us, context.end_us),
                        role=role,
                        reason="Posição ou marcador textual observado; interpretação heurística.",
                    )
                )
        audio = AudioSummary()
        if context.audio and context.audio.available:
            bins = [
                b
                for b in context.audio.bins
                if b.start_us < context.end_us and b.end_us > context.start_us
            ]
            weights = [
                min(b.end_us, context.end_us) - max(b.start_us, context.start_us) for b in bins
            ]
            if weights:
                total = sum(weights)
                audio = AudioSummary(
                    available=True,
                    mean_rms=sum(b.rms * w for b, w in zip(bins, weights, strict=True)) / total,
                    peak_rms=max(b.rms for b in bins),
                    saturation_fraction=sum(
                        b.saturation * w for b, w in zip(bins, weights, strict=True)
                    )
                    / total,
                    pauses=[
                        {
                            "start_us": max(p.start_us, context.start_us),
                            "end_us": min(p.end_us, context.end_us),
                        }
                        for p in context.audio.pauses
                        if p.start_us < context.end_us and p.end_us > context.start_us
                    ][:128],
                )
        missing = ["speakers", "objects", "emotion", "embeddings"]
        if visual.semantic and visual.semantic.available:
            missing.remove("embeddings")
        if not visual.frames:
            missing.append("visual")
        if not audio.available:
            missing.append("audio")
        if not context.word_timestamps_complete:
            missing.append("word_alignment")
        return VideoUnderstanding(
            video_id=context.video_id,
            start_us=context.start_us,
            end_us=context.end_us,
            category=CategoryDetector().detect(context, manual_category=category),
            topics=topics,
            key_phrases=[
                s.text[:200]
                for _, s in segments
                if re.search(
                    r"\b(importante|atenção|atencao|conclusão|conclusao|important)\b", s.text, re.I
                )
            ][:12],
            important_moments=moments,
            scene_changes=[
                s.start_us for s in context.scenes if context.start_us < s.start_us < context.end_us
            ][:128],
            audio=audio,
            visual=visual,
            missing_signals=missing,
        )
