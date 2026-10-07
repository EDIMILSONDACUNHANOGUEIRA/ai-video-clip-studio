"""Login and registration bodies (cloud mode, docs/CLOUD_MODE.md)."""

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class PasswordLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=256)


class Registration(PasswordLogin):
    pass
