from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="STUDIO_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr
    redis_url: SecretStr
    local_api_token: SecretStr = Field(min_length=32, max_length=256)
    session_secret: SecretStr = Field(min_length=32, max_length=256)
    local_user_id: UUID = UUID("00000000-0000-4000-8000-000000000001")
    # Deployment (docs/CLOUD_MODE.md). "local": one operator with the local token, local files
    # (unchanged). "cloud": user accounts, object storage, secure cookies and quotas; the API
    # refuses to start when the configuration does not fit (backend/core/deployment.py).
    deployment_mode: Literal["local", "cloud"] = "local"
    registration_mode: Literal["closed", "open"] = "closed"
    default_plan: str = Field(default="free", pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    login_max_attempts: int = Field(default=5, ge=1, le=50)
    login_window_seconds: int = Field(default=900, ge=60, le=86400)
    # Emails of the account flows (docs/ACCOUNTS.md). The API only queues them: the "mail" worker
    # holds the SMTP credentials and builds the links from STUDIO_PUBLIC_BASE_URL.
    email_enabled: bool = False
    # Commercial features are explicit opt-ins. Existing installations retain their data and plans.
    commercial_enabled: bool = False
    billing_enabled: bool = False
    stripe_test_secret_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    stripe_pro_price_id: str | None = Field(default=None, max_length=100)
    stripe_studio_price_id: str | None = Field(default=None, max_length=100)
    retention_enabled: bool = False
    retention_delete_enabled: bool = False
    retention_source_hours: int = Field(default=48, ge=1, le=8760)
    retention_edit_days: int = Field(default=7, ge=1, le=365)
    retention_bundle_max_bytes: int = Field(default=2 * 1024**3, ge=1024, le=8 * 1024**3)
    retention_bundle_max_items: int = Field(default=500, ge=1, le=5000)
    administration_enabled: bool = False
    marketing_enabled: bool = False
    marketing_batch_size: int = Field(default=20, ge=1, le=100)
    commercial_maintenance_seconds: int = Field(default=3600, ge=60, le=86400)
    # Costs are optional operator estimates in cents; None means unknown, never zero.
    estimated_cpu_cost_cents_per_hour: int | None = Field(default=None, ge=0)
    estimated_gpu_cost_cents_per_hour: int | None = Field(default=None, ge=0)
    email_verification_hours: int = Field(default=24, ge=1, le=168)
    password_reset_minutes: int = Field(default=30, ge=5, le=240)
    email_change_hours: int = Field(default=24, ge=1, le=168)
    public_base_url: str | None = Field(default=None, max_length=200)
    # Cloudflare Turnstile on registration and password reset; required in cloud when people can
    # register or reset by email. Without a secret the check is off (local installations).
    turnstile_site_key: str | None = Field(default=None, max_length=100)
    turnstile_secret_key: SecretStr | None = None
    captcha_timeout_seconds: int = Field(default=5, ge=1, le=20)
    # The web server and the gateway put the browser's address in X-Studio-Client-Ip; trust it only
    # where the API is not reachable directly (rate limits per address, docs/SECURITY.md).
    trust_proxy_client_ip: bool = False
    hsts_max_age: int = Field(default=31536000, ge=0, le=63072000)
    # Defaults follow the mode: JSON logs and per-user storage keys in cloud, today's otherwise.
    log_format: Literal["text", "json"] | None = None
    storage_key_layout: Literal["flat", "user"] | None = None
    storage_root: Path = Path("media")
    # Object storage. "local" keeps everything under storage_root (default, unchanged behavior);
    # "s3" stores objects in an S3-compatible bucket and keeps only workspaces/caches locally.
    storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str | None = Field(default=None, max_length=63)
    s3_endpoint_url: str | None = Field(default=None, max_length=512)
    s3_region: str = Field(default="us-east-1", max_length=64)
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_path_style: bool = False
    s3_prefix: str = Field(default="", max_length=200)
    storage_url_ttl_seconds: int = Field(default=900, ge=30, le=3600)
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    allowed_origins: list[str] = ["http://localhost:8000", "http://127.0.0.1:8000"]
    cookie_secure: bool = False  # Loopback HTTP only; enable for future HTTPS deployments.
    session_max_age: int = Field(default=3600, ge=60, le=86400)
    max_upload_bytes: int = Field(default=2 * 1024**3, ge=1024, le=8 * 1024**3)
    max_duration_seconds: int = Field(default=7200, ge=1, le=14400)
    max_video_width: int = Field(default=3840, ge=16, le=7680)
    max_video_height: int = Field(default=2160, ge=16, le=4320)
    max_pending_jobs: int = Field(default=5, ge=1, le=100)
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    media_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    media_preparation_timeout_seconds: int = Field(default=1800, ge=1, le=3600)
    media_cpu_threads: int = Field(default=2, ge=1, le=16)
    job_lease_seconds: int = Field(default=120, ge=10, le=7200)
    max_job_attempts: int = Field(default=3, ge=1, le=10)
    outbox_lease_seconds: int = Field(default=30, ge=5, le=300)
    retry_base_seconds: int = Field(default=5, ge=1, le=60)
    dispatcher_interval_seconds: float = Field(default=2, ge=0.1, le=60)
    dispatcher_enabled: bool = True
    test_mode: bool = False
    broker_visibility_timeout: int = Field(default=7200, ge=60, le=14400)
    # Upload answers once the cpu-light worker validated the music, or after this bound.
    music_validation_wait_seconds: int = Field(default=45, ge=0, le=120)
    # Animated lower third rendered by HyperFrames on the motion worker (opt-in; FFmpeg fallback).
    motion_enabled: bool = False
    motion_wait_seconds: int = Field(default=120, ge=10, le=600)
    # SAM2/OpenCLIP/Real-ESRGAN on the optional GPU worker; the CPU children are the fallback.
    gpu_offload_enabled: bool = False
    # Generative video through the optional ComfyUI service; each provider is enabled explicitly
    # (STUDIO_GENERATIVE_PROVIDERS, JSON list) after its licence was read. Off by default.
    generative_enabled: bool = False
    generative_providers: list[str] = Field(default_factory=list, max_length=8)
    comfy_url: str = "http://comfy:8188"
    generative_timeout_seconds: int = Field(default=900, ge=60, le=3600)
    asr_model_path: Path = Path("models-cache/tiny")
    asr_timeout_seconds: int = Field(default=180, ge=1, le=3600)
    asr_cpu_threads: int = Field(default=4, ge=1, le=16)
    analysis_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    render_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    job_timeout_seconds: int = Field(default=3600, ge=60, le=7200)
    llm_provider: str = Field(default="disabled", pattern="^(disabled|ollama|openai_compatible)$")
    ollama_url: str = "http://127.0.0.1:11434"
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = ""
    clip_producer_enabled: bool = True
    clip_producer_timeout_seconds: int = Field(default=600, ge=1, le=1800)
    ai_editor_enabled: bool = True
    moment_vision_enabled: bool = False
    moment_vision_model: str = Field(default="", max_length=100)
    moment_vision_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    moment_vision_timeout_seconds: int = Field(default=30, ge=1, le=120)
    # Independent director configuration does not silently enable semantic scoring.
    director_ollama_enabled: bool = False
    director_ollama_model: str = ""
    director_timeout_seconds: int = Field(default=120, ge=1, le=180)
    director_output_tokens: int = Field(default=256, ge=64, le=1024)
    director_cpu_threads: int = Field(default=2, ge=1, le=8)
    sfx_library_root: Path = Path("assets/sfx")
    # STUDIO_CUT_SAFE_MARGIN_MS: silence kept between a clip boundary and speech.
    cut_safe_margin_ms: int = Field(default=120, ge=0, le=1000)
    # Optional visual evidence: no runtime downloads; weights require explicit hashes.
    openclip_enabled: bool = False
    openclip_model_path: Path | None = None
    openclip_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    mediapipe_enabled: bool = True
    mediapipe_face_model_path: Path | None = None
    mediapipe_face_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    mediapipe_pose_model_path: Path | None = None
    mediapipe_pose_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    visual_analysis_timeout_seconds: int = Field(default=30, ge=1, le=30)
    visual_cpu_threads: int = Field(default=2, ge=1, le=4)
    # Professional features are enabled independently and only with local runtimes.
    deepfilter_enabled: bool = False
    audio_offline_verified: bool = False
    deepfilter_binary_path: Path | None = None
    deepfilter_binary_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    deepfilter_model_path: Path | None = None
    deepfilter_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    audio_analysis_timeout_seconds: int = Field(default=60, ge=1, le=120)
    diarization_enabled: bool = False
    pyannote_model_directory: Path | None = None
    pyannote_model_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    professional_quality_enabled: bool = True
    professional_thumbnails_enabled: bool = True
    advanced_gpu_enabled: bool = False
    advanced_models_root: Path | None = None
    advanced_models_manifest_sha256: str | None = None
    advanced_video_timeout_seconds: int = Field(default=120, ge=1, le=300)
    advanced_video_max_frames: int = Field(default=120, ge=2, le=300)
    advanced_offline_verified: bool = False
    advanced_tracking_enabled: bool = False
    # STUDIO_BYTETRACK_ENABLED is the feature-named alias of the tracking switch.
    bytetrack_enabled: bool | None = None
    # Installed OCIO/OTIO bindings can be switched off without uninstalling them.
    ocio_enabled: bool = True
    otio_enabled: bool = True
    sam2_enabled: bool = False
    sam2_model_path: Path | None = None
    sam2_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sam2_source_root: Path | None = None
    sam2_source_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sam2_timeout_seconds: int = Field(default=30, ge=1, le=60)
    sam2_threads: int = Field(default=2, ge=1, le=4)
    sam2_max_memory_mb: int = Field(default=2048, ge=512, le=3072)
    sam2_offline_guard: bool = False
    realesrgan_enabled: bool = False
    realesrgan_model_path: Path | None = None
    realesrgan_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    restoration_timeout_seconds: int = Field(default=120, ge=1, le=120)
    rife_enabled: bool = False
    rife_binary_path: Path | None = None
    rife_binary_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    rife_model_directory: Path | None = None
    rife_model_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    # Deployment attestation: set only where outbound network access is denied.
    visual_offline_verified: bool = False
    pexels_enabled: bool = False
    pexels_api_key: SecretStr = SecretStr("")
    freesound_enabled: bool = False
    freesound_api_key: SecretStr = SecretStr("")
    elevenlabs_enabled: bool = False
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_license_confirmed: bool = False
    asset_max_bytes: int = Field(default=32 * 1024**2, ge=1024, le=64 * 1024**2)
    asset_cache_max_items: int = Field(default=40, ge=1, le=100)
    asset_cache_max_bytes: int = Field(default=256 * 1024**2, ge=1024, le=1024**3)
    asset_timeout_seconds: int = Field(default=60, ge=5, le=180)
    download_timeout_seconds: int = Field(default=600, ge=10, le=3600)
    video_imports_enabled: bool = True
    # Isolated link downloads (docs/SECURITY.md): yt-dlp runs in the download_fetcher container,
    # which has no database, broker or storage credentials. Unset keeps today's in-worker download.
    download_fetcher_url: str | None = Field(default=None, max_length=200)
    download_fetcher_token: SecretStr | None = None
    download_socket_timeout: int = Field(default=15, ge=3, le=60)
    download_node_path: str = "node"
    realtime_enabled: bool = True
    realtime_resync_seconds: int = Field(default=15, ge=2, le=60)
    realtime_max_connections: int = Field(default=32, ge=2, le=256)

    @property
    def is_cloud(self) -> bool:
        return self.deployment_mode == "cloud"

    @field_validator("public_base_url", "turnstile_site_key", "turnstile_secret_key", "download_fetcher_url",
                     "download_fetcher_token", "moment_vision_model_sha256", "stripe_pro_price_id",
                     "stripe_studio_price_id", "estimated_cpu_cost_cents_per_hour",
                     "estimated_gpu_cost_cents_per_hour", mode="before")
    @classmethod
    def empty_is_unset(cls, value):
        # Compose passes unset optional variables as empty strings.
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def captcha_enabled(self) -> bool:
        return bool(self.turnstile_secret_key and self.turnstile_secret_key.get_secret_value())

    @property
    def email_flows(self) -> bool:
        """Confirmation and reset links exist only for accounts and only with a mail worker."""
        return self.is_cloud and self.email_enabled

    @property
    def effective_log_format(self) -> str:
        return self.log_format or ("json" if self.is_cloud else "text")

    @property
    def key_layout(self) -> str:
        return self.storage_key_layout or ("user" if self.is_cloud else "flat")

    @property
    def execution_timeout(self) -> int:
        return min(
            self.job_timeout_seconds, self.broker_visibility_timeout - self.job_lease_seconds - 30
        )

    @model_validator(mode="after")
    def validate_storage_backend(self):
        if self.storage_backend == "s3":
            if not self.s3_bucket:
                raise ValueError("STUDIO_S3_BUCKET is required for the s3 storage backend")
            if self.s3_endpoint_url and not self.s3_endpoint_url.startswith(("https://", "http://")):
                raise ValueError("STUDIO_S3_ENDPOINT_URL must be an http(s) URL")
            if self.s3_prefix and (self.s3_prefix.startswith("/") or not self.s3_prefix.endswith("/")):
                raise ValueError("STUDIO_S3_PREFIX must be relative and end with '/'")
        return self

    @model_validator(mode="after")
    def validate_local_configuration(self):
        if self.database_url.get_secret_value().startswith("sqlite") and self.test_mode:
            pass  # Test-only fallback; production always uses PostgreSQL.
        elif not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Use PostgreSQL with the psycopg driver")
        if not self.redis_url.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("Invalid broker protocol")
        if not self.allowed_hosts or "*" in self.allowed_hosts:
            raise ValueError("Explicit allowed hosts are required")
        if not self.allowed_origins or "*" in self.allowed_origins:
            raise ValueError("Explicit allowed origins are required")
        if self.download_fetcher_url is not None:
            from urllib.parse import urlsplit

            fetcher = urlsplit(self.download_fetcher_url)
            if (fetcher.scheme != "http" or not fetcher.hostname or fetcher.path not in {"", "/"} or fetcher.query
                    or fetcher.username or not self.download_fetcher_token
                    or len(self.download_fetcher_token.get_secret_value()) < 32):
                raise ValueError("STUDIO_DOWNLOAD_FETCHER_URL needs http://host:port and a 32+ character token")
        if self.public_base_url is not None and (
            not self.public_base_url.startswith(("https://", "http://")) or self.public_base_url.endswith("/")
        ):
            raise ValueError("STUDIO_PUBLIC_BASE_URL must be an http(s) origin without a trailing slash")
        if self.broker_visibility_timeout <= self.media_timeout_seconds + self.job_lease_seconds:
            raise ValueError("Broker timeout must exceed task and lease budgets")
        if self.execution_timeout <= 0:
            raise ValueError("Broker timeout must leave a positive execution budget")
        if self.bytetrack_enabled is not None:
            explicit = "advanced_tracking_enabled" in self.model_fields_set
            if explicit and self.advanced_tracking_enabled != self.bytetrack_enabled:
                raise ValueError("Tracking switches disagree; set only one of them")
            self.advanced_tracking_enabled = self.bytetrack_enabled
        return self
