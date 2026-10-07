"""Settings of the model manager role: broker, the models root it may write to, its cache volume
and download bounds. Database credentials, API tokens and processing settings are absent."""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from workers.model_manager.catalog import FREE_SPACE_MARGIN_BYTES


class ModelSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=None, extra="ignore",
                                      hide_input_in_errors=True)

    redis_url: SecretStr
    broker_visibility_timeout: int = Field(default=43_200, ge=60, le=86_400)
    models_root: Path = Path("/models")
    cache_root: Path = Path("/cache")
    models_inventory_interval_seconds: int = Field(default=60, ge=10, le=600)
    # Per read; a stalled connection fails the install instead of hanging it.
    models_download_timeout_seconds: int = Field(default=60, ge=5, le=600)
    models_install_max_seconds: int = Field(default=6 * 3600, ge=60, le=48 * 3600)
    models_free_space_margin_bytes: int = Field(default=FREE_SPACE_MARGIN_BYTES, ge=0)

    @property
    def execution_timeout(self) -> int:
        return self.models_install_max_seconds + 120
