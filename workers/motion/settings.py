"""Settings of the motion worker: broker, storage and the pinned HyperFrames runtime.

Database credentials, API tokens and processing settings are deliberately absent: the container
that runs a browser never receives them.
"""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MotionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=None, extra="ignore",
                                      hide_input_in_errors=True)

    redis_url: SecretStr
    broker_visibility_timeout: int = Field(default=7200, ge=60, le=14400)
    storage_backend: Literal["local", "s3"] = "local"
    storage_root: Path = Path("/var/lib/studio/media")
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_path_style: bool = False
    s3_prefix: str = ""
    motion_render_timeout_seconds: int = Field(default=180, ge=30, le=600)
    hyperframes_cli: Path = Path("/opt/hyperframes/node_modules/hyperframes/dist/cli.js")
    motion_node_path: Path = Path("/usr/local/bin/node")
    motion_browser_path: Path = Path("/opt/chrome-headless-shell-linux64/chrome-headless-shell")
    motion_ffmpeg_path: Path = Path("/usr/bin/ffmpeg")
    motion_ffprobe_path: Path = Path("/usr/bin/ffprobe")

    @model_validator(mode="after")
    def validate_storage(self):
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("STUDIO_S3_BUCKET is required for the s3 storage backend")
        return self

    @property
    def execution_timeout(self) -> int:
        return self.motion_render_timeout_seconds + 60
