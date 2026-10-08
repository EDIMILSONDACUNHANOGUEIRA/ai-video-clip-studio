"""Settings of the mail worker: the broker and the SMTP server, nothing else.

Database credentials, API tokens and storage settings are deliberately absent. Resend (production)
is used through its SMTP relay: host ``smtp.resend.com``, port 465 with ``ssl`` (or 587 with
``starttls``), user ``resend`` and the API key as the password. Mailpit (tests) listens without TLS
on the internal network, which is the only case where ``none`` is accepted.
"""

from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLAINTEXT_HOSTS = {"localhost", "127.0.0.1", "::1", "mailpit"}


class MailSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=None, extra="ignore",
                                      hide_input_in_errors=True)

    redis_url: SecretStr
    broker_visibility_timeout: int = Field(default=7200, ge=60, le=14400)
    smtp_host: str = Field(min_length=1, max_length=253)
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_security: Literal["ssl", "starttls", "none"] = "ssl"
    smtp_username: str | None = Field(default=None, max_length=320)
    smtp_password: SecretStr | None = None
    smtp_timeout_seconds: int = Field(default=20, ge=3, le=120)
    mail_from: str = Field(min_length=3, max_length=320)
    mail_brand: str = Field(default="ClipStudio", min_length=1, max_length=40, pattern=r"^[\w .-]+$")
    public_base_url: str = Field(min_length=8, max_length=200)

    @model_validator(mode="after")
    def validate_transport(self):
        if self.smtp_security == "none" and self.smtp_host.lower() not in PLAINTEXT_HOSTS:
            raise ValueError("SMTP without TLS is accepted only for a local test server (Mailpit)")
        if not self.public_base_url.startswith(("https://", "http://")) or self.public_base_url.endswith("/"):
            raise ValueError("STUDIO_PUBLIC_BASE_URL must be an http(s) origin without a trailing slash")
        if any(character in self.mail_from for character in "\r\n"):
            raise ValueError("Invalid sender")
        return self

    @property
    def execution_timeout(self) -> int:
        return self.smtp_timeout_seconds * 3 + 30
