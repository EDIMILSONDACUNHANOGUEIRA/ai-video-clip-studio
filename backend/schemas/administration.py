"""Closed, bounded commands. No HTML or provider URLs are accepted from clients."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Reason(Command):
    reason: str = Field(min_length=5, max_length=300)

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value):
        if len(value.strip()) < 5 or any(ord(char) < 32 for char in value):
            raise ValueError("Provide a plain-text reason")
        return value.strip()


class AdminCreateUser(Reason):
    email: str = Field(max_length=320)
    password: SecretStr = Field(min_length=12, max_length=256)
    role: Literal["user", "admin"] = "user"
    plan: str = Field(default="free", pattern=r"^[a-z][a-z0-9_-]{1,39}$")


class AdminUpdateUser(Reason):
    disabled: bool | None = None
    role: Literal["user", "admin"] | None = None


class PlanGrant(Reason):
    plan: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    storage_bytes: int | None = Field(default=None, ge=0, le=8 * 1024**4)
    cpu_render_seconds: int | None = Field(default=None, ge=0, le=31536000)
    gpu_seconds: int | None = Field(default=None, ge=0, le=31536000)
    generative_jobs: int | None = Field(default=None, ge=0, le=100000)


class MarketingConsent(Command):
    email_consent: bool
    analytics_consent: bool


class PlanDefinition(Reason):
    title: str = Field(min_length=3, max_length=80)
    storage_bytes: int | None = Field(default=None, ge=0, le=8 * 1024**4)
    cpu_render_seconds: int | None = Field(default=None, ge=0, le=31536000)
    gpu_seconds: int | None = Field(default=None, ge=0, le=31536000)
    generative_jobs: int | None = Field(default=None, ge=0, le=100000)
    period_days: int = Field(default=30, ge=1, le=366)


class CampaignCommand(Reason):
    title: str = Field(min_length=3, max_length=100)
    subject: str = Field(default="Volte a editar com o ClipStudio", min_length=3, max_length=120)
    body: str = Field(default="Continue seu próximo vídeo com {discount}% de desconto no primeiro mês. Seu cupom é {code} e vale até {expires}.", min_length=10, max_length=2000)
    enabled: bool = False
    inactivity_days: int = Field(default=14, ge=1, le=365)
    discount_percent: int = Field(default=30, ge=1, le=80)
    validity_days: int = Field(default=7, ge=1, le=30)

    @field_validator("subject", "title")
    @classmethod
    def no_header_injection(cls, value):
        if any(ord(char) < 32 for char in value):
            raise ValueError("Plain text required")
        return value.strip()

    @field_validator("body")
    @classmethod
    def closed_template(cls, value):
        from string import Formatter
        if "<" in value or ">" in value or "http:" in value.lower() or "https:" in value.lower():
            raise ValueError("Use plain text without external links")
        try:
            for _, name, spec, conversion in Formatter().parse(value):
                if name is not None and (name not in {"discount", "code", "expires"} or spec or conversion):
                    raise ValueError("Only discount, code and expires placeholders are supported")
        except (ValueError, KeyError):
            raise ValueError("Invalid campaign template") from None
        return value


class OfferCapability(Command):
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


class Unsubscribe(OfferCapability):
    offer_id: UUID


class Visit(Command):
    visitor_id: UUID
    event: Literal["visit", "pricing", "checkout"]
