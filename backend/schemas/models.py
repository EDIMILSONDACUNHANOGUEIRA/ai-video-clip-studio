"""Requests of the model manager; every action is explicit and confirmed (docs/MODELS.md)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelInstall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    license_acknowledged: Literal[True]
    confirmed: Literal[True]


class ModelUninstall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(pattern=r"^[0-9a-f]{64}$")
    # The operator types the model id, as in the deletion dialogs.
    confirm_model_id: str = Field(min_length=2, max_length=64)


class ModelCacheCleanup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    areas: list[Literal["gpu", "comfy", "models", "staging"]] = Field(min_length=1, max_length=4)
    confirmed: Literal[True]
