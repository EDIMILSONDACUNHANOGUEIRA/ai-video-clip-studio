"""Human-declared music tags, distinct from measured acoustic evidence."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class MusicEditorialTags(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    mood: Literal["calm", "neutral", "bright", "dramatic", "energetic"] | None = None
    genre: (
        Literal["ambient", "acoustic", "electronic", "cinematic", "instrumental", "other"] | None
    ) = None


def declared_tags(metadata: dict) -> dict:
    tags = MusicEditorialTags.model_validate(metadata.get("editorial_tags", {}))
    return tags.model_dump(exclude_none=True)
