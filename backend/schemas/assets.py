"""Public, curated queries only. Client URLs, transcripts and paths are forbidden."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel

PUBLIC_TOPICS = {
    "technology": "technology computer",
    "data_center": "modern data center servers",
    "artificial_intelligence": "artificial intelligence technology",
    "education": "books learning",
    "nature": "forest nature",
    "city": "city skyline",
    "business": "office workspace",
    "gaming": "gaming controller",
    "abstract": "abstract background",
    "soft_impact": "soft impact",
    "click": "short click",
    "whoosh": "short whoosh",
}
Topic = Literal[
    "technology",
    "data_center",
    "artificial_intelligence",
    "education",
    "nature",
    "city",
    "business",
    "gaming",
    "abstract",
    "soft_impact",
    "click",
    "whoosh",
]


class AssetSuggestion(StrictModel):
    topic: Topic
    query: str = Field(min_length=1, max_length=80)
    segment_index: int = Field(ge=0)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    method: Literal["local_lexical_context"] = "local_lexical_context"

    @model_validator(mode="after")
    def public_query(self):
        if self.query != PUBLIC_TOPICS[self.topic] or self.end_us <= self.start_us:
            raise ValueError("Only curated public queries and valid source evidence are allowed")
        return self


class AssetJobRequest(StrictModel):
    operation: Literal["search", "import", "generate"] = "search"
    provider: Literal["pexels", "freesound", "elevenlabs"]
    kind: Literal["video", "image", "sound"]
    topic: Topic
    public_query_authorized: bool = False
    source_artifact_id: str | None = Field(default=None, pattern=r"^[0-9a-fA-F-]{36}$")
    candidate_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    paid_generation_authorized: bool = False

    @model_validator(mode="after")
    def controls(self):
        if not self.public_query_authorized:
            raise ValueError("Explicit authorization for the public topic is required")
        if (self.provider == "pexels") != (self.kind in {"video", "image"}):
            raise ValueError("Provider and kind mismatch")
        if (self.kind == "sound") != (self.topic in {"soft_impact", "click", "whoosh"}):
            raise ValueError("Topic and kind mismatch")
        if self.operation == "import":
            if not self.source_artifact_id or not self.candidate_id:
                raise ValueError("Select an owned search candidate")
        elif self.source_artifact_id or self.candidate_id:
            raise ValueError("Unexpected candidate")
        if self.provider == "elevenlabs":
            if self.operation != "generate" or not self.paid_generation_authorized:
                raise ValueError("Paid generation requires explicit authorization")
        elif self.operation == "generate" or self.paid_generation_authorized:
            raise ValueError("Unexpected paid generation")
        return self


class AssetPlacement(StrictModel):
    artifact_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    start_us: int = Field(ge=0, le=14_400_000_000)
    end_us: int = Field(gt=0, le=14_400_000_000)

    @model_validator(mode="after")
    def interval(self):
        if not 0 < self.end_us - self.start_us <= 4_000_000:
            raise ValueError("Asset placement must last at most four seconds")
        return self


class LocalAssetJobRequest(StrictModel):
    source_artifact_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    kind: Literal["video", "image", "sound"]
    topic: Topic

    @model_validator(mode="after")
    def controls(self):
        if (self.kind == "sound") != (self.topic in {"soft_impact", "click", "whoosh"}):
            raise ValueError("Asset topic and kind mismatch")
        return self


class GenerativeAssetRequest(StrictModel):
    """AI B-roll generated locally from a frame of the clip (docs/GENERATIVE_COMFYUI.md).

    Only a provider id from the server catalog, a plain-text prompt, a duration and a time inside
    the clip; graphs, models and paths are chosen by the server."""

    provider: str = Field(pattern=r"^[a-z0-9_]{3,40}$")
    prompt: str = Field(min_length=3, max_length=300)
    duration_s: Literal[2, 3, 4] = 3
    frame_us: int = Field(ge=0, le=14_400_000_000)
    license_acknowledged: bool = False

    @model_validator(mode="after")
    def controls(self):
        if any(ord(c) < 32 or ord(c) == 127 or c in "{}<>\\" for c in self.prompt) or not self.prompt.strip():
            raise ValueError("Expected a plain-text prompt")
        if not self.license_acknowledged:
            raise ValueError("The model licence must be acknowledged")
        return self
