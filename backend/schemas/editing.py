"""Versioned editorial proposals, separate from the renderer's source/output EDL."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from backend.schemas.moments import MomentEditingOptions

Category = Literal[
    "podcast",
    "gameplay",
    "educational",
    "storytelling",
    "motivational",
    "vlog",
    "interview",
    "technology",
    "news",
    "tutorial",
    "product",
    "unknown",
]
Intensity = Literal["natural", "professional", "dynamic", "high_energy", "soft", "high"]
CaptionStyle = Literal["Minimal", "Bold", "Podcast", "Dynamic", "Karaoke", "Clean", "Hormozi", "Neon", "Impacto", "Caixa"]
Time = Annotated[int, Field(ge=0, le=14_400_000_000)]
PlainText = Annotated[str, Field(min_length=1, max_length=500)]
EvidenceRef = Annotated[str, Field(pattern=r"^(segment:\d+|scene:\d+|word:\d+:\d+|audio:\d+:\d+)$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
        frozen=True,
    )


class SourceInterval(StrictModel):
    start_us: Time
    end_us: Time

    @model_validator(mode="after")
    def ordered(self):
        if self.end_us <= self.start_us:
            raise ValueError("Expected a positive source interval")
        return self


class SourceWord(StrictModel):
    text: str = Field(min_length=1, max_length=500)
    start_us: Time | None = None
    end_us: Time | None = None
    timestamp_source: Literal["asr_word", "unknown"] = "unknown"

    @model_validator(mode="after")
    def alignment(self):
        if (self.start_us is None) != (self.end_us is None):
            raise ValueError("Both word timestamps must be present or absent")
        if self.start_us is not None and self.end_us < self.start_us:
            raise ValueError("Invalid word alignment")
        return self


class SourceSegment(SourceInterval):
    text: str = Field(min_length=1, max_length=16_000)
    words: list[SourceWord] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def word_bounds(self):
        previous = self.start_us
        for word in self.words:
            if word.start_us is not None:
                if not self.start_us <= previous <= word.start_us <= word.end_us <= self.end_us:
                    raise ValueError("Word timestamps must be ordered inside their segment")
                previous = word.start_us
        return self


class SourceScene(SourceInterval):
    change_score: float = Field(default=0.0, ge=0, le=1)


class AudioBin(SourceInterval):
    rms: float = Field(ge=0, le=1)
    saturation: float = Field(ge=0, le=1)
    silence: bool


class AudioEvidence(StrictModel):
    available: bool
    bins: list[AudioBin] = Field(default_factory=list, max_length=150_000)
    pauses: list[SourceInterval] = Field(default_factory=list, max_length=10_000)

    @model_validator(mode="after")
    def measurements(self):
        if self.available != bool(self.bins):
            raise ValueError("Audio availability must agree with measured bins")
        previous = 0
        for item in self.bins:
            if item.start_us < previous:
                raise ValueError("Measured audio bins must be disjoint and ordered")
            previous = item.end_us
        if self.pauses != sorted(self.pauses, key=lambda item: item.start_us):
            raise ValueError("Measured pause suggestions must be ordered")
        return self


class EditingContext(StrictModel):
    video_id: UUID
    clip_id: UUID | None = None
    source_duration_us: Time
    start_us: Time
    end_us: Time
    segments: list[SourceSegment] = Field(default_factory=list, max_length=5000)
    scenes: list[SourceScene] = Field(default_factory=list, max_length=15_000)
    audio: AudioEvidence | None = None
    word_timestamps_complete: bool = False
    people_count: int | None = Field(default=None, ge=0, le=100)
    dramatic_pauses: list[SourceInterval] = Field(default_factory=list, max_length=256)
    key_segment_indices: list[int] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def source_bounds(self):
        if not 0 <= self.start_us < self.end_us <= self.source_duration_us:
            raise ValueError("Editing window must lie inside its source")
        if self.end_us - self.start_us > 120_000_000:
            raise ValueError("Plan one clip at a time, up to 120 seconds")
        if sum(len(item.words) for item in self.segments) > 100_000:
            raise ValueError("Transcript exceeds total word limit")
        for items in (self.segments, self.scenes, self.dramatic_pauses):
            previous = -1
            for item in items:
                if item.end_us > self.source_duration_us or item.start_us < previous:
                    raise ValueError("Evidence must be ordered and internal to the source")
                previous = item.start_us
        if self.audio:
            for item in [*self.audio.bins, *self.audio.pauses]:
                if item.end_us > self.source_duration_us:
                    raise ValueError("Audio evidence lies outside the source")
        if len(set(self.key_segment_indices)) != len(self.key_segment_indices) or any(
            type(index) is not int or not 0 <= index < len(self.segments)
            for index in self.key_segment_indices
        ):
            raise ValueError("Key moments must reference existing segments")
        return self


class EditingOptions(StrictModel):
    category: Category | None = None
    intensity: Intensity = "professional"
    captions: bool = True
    caption_emphasis: bool = True
    zoom: bool = True
    remove_pauses: bool = False
    transitions: bool = False
    sound_effects: bool = False
    creative_presets: bool = False
    local_visual_assets: bool = False
    normalize_audio: bool = False
    reduce_noise: bool = False
    auto_music: bool = False
    subject_aware_layout: bool = False
    smart_cut: bool = False
    smart_zoom: bool = False
    smart_captions: bool = False
    beat_sync: bool = False
    template_color: bool = False
    moment_editing: MomentEditingOptions | None = None

    @model_serializer(mode="wrap")
    def compatible_options(self, handler):
        # Saved request hashes retain the original eight fields, even when nested.
        values = handler(self)
        if self.moment_editing is None:
            values.pop("moment_editing", None)
        for key in (
            "creative_presets",
            "local_visual_assets",
            "normalize_audio",
            "reduce_noise",
            "auto_music",
            "subject_aware_layout",
            "smart_cut",
            "smart_zoom",
            "smart_captions",
            "beat_sync",
            "template_color",
        ):
            if values.get(key) is False:
                values.pop(key)
        return values

    @field_validator("category")
    @classmethod
    def selectable_category(cls, value):
        if value == "unknown":
            raise ValueError("Unknown is an automatic fallback, not a manual category")
        return value


class VisualPlacement(SourceInterval):
    artifact_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")

    @model_validator(mode="after")
    def short_visual(self):
        if self.end_us - self.start_us > 4_000_000:
            raise ValueError("Visuals are limited to four seconds")
        return self


class AIEditRequest(StrictModel):
    expected_revision: int = Field(ge=1, le=1_000_000)
    options: EditingOptions = Field(default_factory=EditingOptions)
    source_plan_id: str | None = Field(default=None, pattern=r"^[0-9a-fA-F-]{36}$")
    disabled_decisions: list[int] = Field(default_factory=list, max_length=256)
    visual_assets: list[VisualPlacement] = Field(default_factory=list, max_length=3)
    sound_asset_ids: list[str] = Field(default_factory=list, max_length=3)
    creative_effects: list[dict] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def manual_controls(self):
        from backend.schemas.effects import CreativeEffect

        for value in self.creative_effects:
            CreativeEffect.model_validate(value)
        if self.disabled_decisions and not self.source_plan_id:
            raise ValueError("Manual decisions require a saved plan")
        if len(set(self.disabled_decisions)) != len(self.disabled_decisions) or any(
            not 0 <= n <= 255 for n in self.disabled_decisions
        ):
            raise ValueError("Invalid decision indexes")
        if len(set(self.sound_asset_ids)) != len(self.sound_asset_ids):
            raise ValueError("Duplicate sound assets")
        for value in [
            self.source_plan_id,
            *self.sound_asset_ids,
            *[a.artifact_id for a in self.visual_assets],
        ]:
            if value is not None:
                UUID(value)
        return self


class ContentFeatures(StrictModel):
    duration_us: Time
    transcript_words_per_second: float | None = Field(default=None, ge=0)
    scene_changes_per_minute: float | None = Field(default=None, ge=0)
    people_count: int | None = Field(default=None, ge=0, le=100)
    mean_rms: float | None = Field(default=None, ge=0, le=1)


class CategoryDetection(StrictModel):
    category: Category
    confidence: float = Field(ge=0, le=1)
    method: Literal["manual", "heuristic", "insufficient_evidence"]
    confidence_calibrated: Literal[False] = False
    evidence: list[PlainText] = Field(default_factory=list, max_length=32)
    missing_signals: list[Literal["transcript", "scenes", "audio", "people"]] = Field(
        default_factory=list,
        max_length=4,
    )
    features: ContentFeatures


class EditingProfile(StrictModel):
    version: Literal["category-presets-v1"] = "category-presets-v1"
    category: Category
    intensity: Intensity
    pace: Literal["natural", "moderate", "fast", "narrative", "progressive"]
    caption_style: CaptionStyle
    font_size: int = Field(ge=28, le=100)
    max_words: int = Field(ge=1, le=12)
    zoom_interval_us: int = Field(ge=2_000_000)
    max_zoom_scale: float = Field(ge=1, le=1.25)
    preserve_pauses: bool
    min_pause_us: int = Field(ge=700_000, le=5_000_000)
    padding_us: int = Field(ge=150_000, le=500_000)
    music_volume: float = Field(ge=0, le=0.15)
    music_ducking: Literal[True] = True
    transition: Literal["discreet", "quick", "smooth", "light"]
    broll_frequency: Literal["rare", "occasional", "contextual"]
    sfx_frequency: Literal["rare", "moderate", "frequent"]
    crop_mode: Literal["auto"] = "auto"


class Action(StrictModel):
    reason: PlainText
    model_reason: PlainText | None = None  # Untrusted subjective annotation, never executed.
    evidence_refs: list[EvidenceRef] = Field(min_length=1, max_length=16)
    origin: Literal["rules", "local_llm"] = "rules"

    @field_validator("reason", "model_reason")
    @classmethod
    def plain_reason(cls, value):
        if value is None:
            return value
        if not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Expected nonempty plain text explanation")
        return value.strip()


class ZoomAction(Action):
    type: Literal["zoom"] = "zoom"
    scale: float = Field(gt=1, le=1.25)


class CaptionAction(Action):
    type: Literal["caption"] = "caption"
    origin: Literal["rules"] = "rules"
    style: CaptionStyle
    font_size: int = Field(ge=28, le=100)
    max_words: int = Field(ge=1, le=12)


class CaptionEmphasisAction(Action):
    type: Literal["caption_emphasis"] = "caption_emphasis"
    words: list[PlainText] = Field(min_length=1, max_length=5)


class PauseRemovalAction(Action):
    type: Literal["pause_removal"] = "pause_removal"
    origin: Literal["rules"] = "rules"
    requires_review: Literal[True] = True


class TransitionAction(Action):
    type: Literal["transition"] = "transition"
    origin: Literal["rules"] = "rules"
    kind: Literal["fade_through_black"] = "fade_through_black"


class SoundEffectAction(Action):
    type: Literal["sound_effect"] = "sound_effect"
    origin: Literal["rules"] = "rules"
    asset_id: Literal["soft_impact", "click", "whoosh"] = "soft_impact"
    volume: float = Field(default=0.08, gt=0, le=0.12)


VisualTopic = Literal[
    "technology",
    "data_center",
    "artificial_intelligence",
    "education",
    "nature",
    "business",
    "gaming",
]
ArtifactId = Annotated[
    str, Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
]
Checksum = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class OwnedVisualAsset(StrictModel):
    """Trusted bounded catalog snapshot, without a storage path or private title."""

    artifact_id: ArtifactId
    sha256: Checksum
    kind: Literal["image", "video"]
    topic: VisualTopic
    duration_us: int = Field(ge=500_000, le=600_000_000)
    eligible_segment_indices: list[int] = Field(min_length=1, max_length=4)

    @field_validator("eligible_segment_indices")
    @classmethod
    def original_indices(cls, values):
        if len(set(values)) != len(values) or any(not 0 <= i <= 4999 for i in values):
            raise ValueError("Invalid catalog evidence indexes")
        return values


class CreativePresetAction(Action):
    type: Literal["creative_preset"] = "creative_preset"
    origin: Literal["local_llm"] = "local_llm"
    name: Literal["vignette", "color_grade"]
    strength: Literal[0.15] = 0.15


class VisualAssetAction(Action):
    type: Literal["visual_asset"] = "visual_asset"
    origin: Literal["local_llm"] = "local_llm"
    artifact_id: ArtifactId
    sha256: Checksum
    kind: Literal["image", "video"]
    topic: VisualTopic
    asset_duration_us: int = Field(ge=500_000, le=600_000_000)


EditingAction = Annotated[
    ZoomAction
    | CaptionAction
    | CaptionEmphasisAction
    | PauseRemovalAction
    | TransitionAction
    | SoundEffectAction
    | CreativePresetAction
    | VisualAssetAction,
    Field(discriminator="type"),
]


class EditingDecision(SourceInterval):
    action: EditingAction


class AudioPolicy(StrictModel):
    music_volume: float = Field(ge=0, le=0.15)
    ducking: Literal[True] = True
    normalization: Literal["not_assessed", "consider_normalization", "preserve"]
    measured_rms: float | None = Field(default=None, ge=0, le=1)
    music_asset_selected: Literal[False] = False


class PlanEvidence(SourceInterval):
    ref: EvidenceRef
    text: str | None = Field(default=None, max_length=500)


class EditDecisionList(StrictModel):
    version: Literal["ai-edit-plan-v1"] = "ai-edit-plan-v1"
    planning_only: Literal[True] = True
    timeline_basis: Literal["canonical_video"] = "canonical_video"
    unit: Literal["microseconds"] = "microseconds"
    video_id: UUID
    clip_id: UUID | None = None
    source_duration_us: Time
    start_us: Time
    end_us: Time
    category: CategoryDetection
    profile: EditingProfile
    audio_policy: AudioPolicy
    evidence: list[PlanEvidence] = Field(default_factory=list, max_length=512)
    timeline: list[EditingDecision] = Field(default_factory=list, max_length=256)
    llm_status: Literal["disabled", "applied", "fallback"] = "disabled"
    warnings: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def valid_plan(self):
        if not 0 <= self.start_us < self.end_us <= self.source_duration_us:
            raise ValueError("Invalid plan source interval")
        if self.end_us - self.start_us > 120_000_000:
            raise ValueError("Plan window exceeds clip limit")
        if self.category.category != self.profile.category:
            raise ValueError("Category and preset must agree")
        evidence = {item.ref: item for item in self.evidence}
        if len(evidence) != len(self.evidence) or any(
            item.end_us > self.source_duration_us for item in self.evidence
        ):
            raise ValueError("Duplicate or out-of-source evidence")
        previous = -1
        seen = set()
        zoom_end, pause_end, removed = self.start_us, self.start_us, 0
        pauses = []
        zoom_start, zoom_count, emphasis_count = None, 0, 0
        for item in self.timeline:
            if not self.start_us <= item.start_us < item.end_us <= self.end_us:
                raise ValueError("Decision lies outside the planning window")
            if item.start_us < previous:
                raise ValueError("Timeline must be ordered by source start")
            previous = item.start_us
            signature = item.model_dump_json()
            if signature in seen:
                raise ValueError("Duplicate decision")
            seen.add(signature)
            refs = [evidence.get(ref) for ref in item.action.evidence_refs]
            if any(ref is None for ref in refs) or not any(
                item.start_us < ref.end_us and item.end_us > ref.start_us for ref in refs
            ):
                raise ValueError("Decision must reference intersecting evidence")
            if isinstance(item.action, ZoomAction):
                zoom_count += 1
                if (
                    item.start_us < zoom_end
                    or item.action.scale > self.profile.max_zoom_scale
                    or zoom_count > 12
                    or (
                        zoom_start is not None
                        and item.start_us - zoom_start < self.profile.zoom_interval_us
                    )
                ):
                    raise ValueError("Overlapping or excessive zoom")
                zoom_start = item.start_us
                zoom_end = item.end_us
            if isinstance(item.action, CaptionEmphasisAction):
                emphasis_count += 1
                if emphasis_count > 24 or not all(
                    any(
                        ref.ref.startswith("word:")
                        and ref.text == word
                        and ref.start_us == item.start_us
                        and ref.end_us == item.end_us
                        for ref in refs
                    )
                    for word in item.action.words
                ):
                    raise ValueError("Emphasis must match an aligned evidence word")
            if isinstance(item.action, PauseRemovalAction):
                if (
                    item.start_us < pause_end
                    or self.profile.preserve_pauses
                    or item.end_us - item.start_us < self.profile.min_pause_us
                ):
                    raise ValueError("Overlapping or protected pause removal")
                pause_end = item.end_us
                if not any(ref.ref == f"audio:{item.start_us}:{item.end_us}" for ref in refs):
                    raise ValueError("Pause removal requires its measured interval")
                removed += item.end_us - item.start_us
                pauses.append(item)
        duration = self.end_us - self.start_us
        if removed and (removed * 2 > duration or duration - removed < 1_000_000):
            raise ValueError("Pause removal exceeds preservation limits")
        for kind in (CreativePresetAction, VisualAssetAction):
            choices = [item for item in self.timeline if isinstance(item.action, kind)]
            if len(choices) > 1 or any(
                item.end_us - item.start_us > min(2_000_000, (duration - removed) // 4)
                for item in choices
            ):
                raise ValueError("Autonomous effects exceed preservation budget")
        for item in self.timeline:
            if isinstance(
                item.action,
                (ZoomAction, CaptionEmphasisAction, CreativePresetAction, VisualAssetAction),
            ) and any(
                item.start_us < pause.end_us and item.end_us > pause.start_us for pause in pauses
            ):
                raise ValueError("Effect overlaps removed source interval")
        return self


class SuggestedZoom(StrictModel):
    type: Literal["zoom"]
    segment_index: int = Field(ge=0, le=4999)
    scale: float = Field(gt=1, le=1.25)
    reason: PlainText


class SuggestedEmphasis(StrictModel):
    type: Literal["caption_emphasis"]
    segment_index: int = Field(ge=0, le=4999)
    word_index: int = Field(ge=0, le=1999)
    reason: PlainText


class SuggestedCreativePreset(StrictModel):
    type: Literal["creative_preset"]
    segment_index: int = Field(ge=0, le=4999)
    name: Literal["vignette", "color_grade"]
    reason: PlainText


class SuggestedVisualAsset(StrictModel):
    type: Literal["visual_asset"]
    segment_index: int = Field(ge=0, le=4999)
    artifact_id: ArtifactId
    reason: PlainText


class EditingSuggestions(StrictModel):
    """LLM suggests existing evidence IDs, never source times, cuts or commands."""

    suggestions: list[
        Annotated[
            SuggestedZoom | SuggestedEmphasis | SuggestedCreativePreset | SuggestedVisualAsset,
            Field(discriminator="type"),
        ]
    ] = Field(default_factory=list, max_length=2)
