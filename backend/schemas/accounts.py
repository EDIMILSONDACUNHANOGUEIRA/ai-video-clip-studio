"""Bodies of the account routes (cloud mode, docs/CLOUD_MODE.md and docs/ACCOUNTS.md)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class PasswordLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: SecretStr = Field(min_length=1, max_length=256)


class Registration(PasswordLogin):
    captcha: str | None = Field(default=None, max_length=2048)
    accept_terms: bool = False  # the Terms of Use and the Privacy Policy (LGPD consent record)


class ForgotPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    captcha: str | None = Field(default=None, max_length=2048)


class LinkToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=64)


class PasswordReset(LinkToken):
    password: SecretStr = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: SecretStr = Field(min_length=1, max_length=256)


class EmailChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_email: str = Field(min_length=3, max_length=320)


class AccountDeletion(BaseModel):
    """The password and the typed word, so a stolen session alone cannot delete the account."""

    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1, max_length=256)
    confirmation: Literal["EXCLUIR"]
