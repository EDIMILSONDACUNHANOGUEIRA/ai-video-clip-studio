"""Settings of the GPU worker: broker and the verified model mounts it runs on CUDA.

Database credentials, API tokens and processing settings are deliberately absent.
"""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class GpuSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=None, extra="ignore",
                                      hide_input_in_errors=True)

    redis_url: SecretStr
    broker_visibility_timeout: int = Field(default=7200, ge=60, le=14400)
    gpu_operation_timeout_seconds: int = Field(default=60, ge=5, le=300)
    # SAM2 (same verified bundle and guards as the CPU worker).
    sam2_enabled: bool = False
    sam2_offline_guard: bool = False
    sam2_model_path: Path | None = None
    sam2_model_sha256: str | None = None
    sam2_source_root: Path | None = None
    sam2_source_manifest_sha256: str | None = None
    # Real-ESRGAN.
    realesrgan_enabled: bool = False
    advanced_offline_verified: bool = False
    realesrgan_model_path: Path | None = None
    realesrgan_model_sha256: str | None = None
    # OpenCLIP.
    openclip_enabled: bool = False
    openclip_model_path: Path | None = None
    openclip_model_sha256: str | None = None

    @property
    def execution_timeout(self) -> int:
        return self.gpu_operation_timeout_seconds + 60
