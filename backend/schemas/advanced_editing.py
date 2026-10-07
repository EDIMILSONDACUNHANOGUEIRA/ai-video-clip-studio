"""Explicit per-revision controls for optional professional editing tools."""

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel


class SubjectRegion(StrictModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def bounds(self):
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("The subject region must fit inside the image")
        return self


class ThumbnailOverlay(StrictModel):
    """Optional text drawn on platform thumbnails; plain data only."""

    title: str = Field(min_length=3, max_length=40)
    cta: str | None = Field(default=None, max_length=24)

    @model_validator(mode="after")
    def plain(self):
        for value in (self.title, self.cta):
            if value is not None and any(ord(c) < 32 or c in "{}<>\\" for c in value):
                raise ValueError("Thumbnail text must be plain")
        return self


class AdvancedEditingOptions(StrictModel):
    voice_enhancement: bool = False
    speaker_analysis: bool = False
    color: dict | None = None
    quality_review: bool = False
    thumbnails: bool = False
    object_tracking: bool = False
    segment_subject: bool = False
    subject_region: SubjectRegion | None = None
    upscale: bool = False
    interpolate: bool = False
    thumbnail_presets: bool = False
    thumbnail_text: ThumbnailOverlay | None = None

    @model_validator(mode="after")
    def permitted_controls(self):
        if self.color is not None:
            from backend.schemas.color import ColorProfile

            ColorProfile.model_validate(self.color)
        if self.segment_subject and self.subject_region is None:
            raise ValueError("Segmentation requires an explicitly selected subject region")
        if self.subject_region is not None and not self.segment_subject:
            raise ValueError("A subject region requires segmentation")
        if (self.thumbnail_presets or self.thumbnail_text is not None) and not self.thumbnails:
            raise ValueError("Thumbnail presets require thumbnails")
        return self

    def requested(self):
        return self.color is not None or any(
            getattr(self, name)
            for name in (
                "voice_enhancement", "speaker_analysis", "quality_review", "thumbnails",
                "object_tracking", "segment_subject", "upscale", "interpolate",
            )
        )
