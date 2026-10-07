"""Measured, conservative voice processing; never arbitrary audio filters."""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from backend.schemas.editing import StrictModel


class AudioProcessingOptions(StrictModel):
    normalize_audio: StrictBool = False
    reduce_noise: StrictBool = False


class AudioProcessingPlan(StrictModel):
    version: Literal["voice-processing-v1"] = "voice-processing-v1"
    options: AudioProcessingOptions
    edl_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    input_volume: float = Field(ge=0, le=4, allow_inf_nan=False)
    voice_rms: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    sample_peak: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    noise_rms: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    noise_flatness: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    measured_voice_us: int = Field(default=0, ge=0, le=120_000_000)
    measured_noise_us: int = Field(default=0, ge=0, le=120_000_000)
    gain_db: float = Field(default=0, ge=-6, le=6, allow_inf_nan=False)
    noise_reduction_db: Literal[0, 6] = 0
    noise_floor_dbfs: float | None = Field(default=None, ge=-60, le=-25, allow_inf_nan=False)
    normalization_reason: Literal[
        "disabled",
        "unavailable",
        "no_audio",
        "muted",
        "alignment_unavailable",
        "voice_unavailable",
        "manual_volume_preserved",
        "balanced",
        "applied",
        "peak_limited",
    ] = "disabled"
    noise_reason: Literal[
        "disabled",
        "unavailable",
        "no_audio",
        "muted",
        "alignment_unavailable",
        "voice_unavailable",
        "no_protected_gap",
        "noise_not_eligible",
        "applied",
    ] = "disabled"

    @property
    def normalization_applied(self) -> bool:
        return abs(self.gain_db) > 0.01

    @property
    def noise_removal_applied(self) -> bool:
        return self.noise_reduction_db != 0

    @model_validator(mode="after")
    def measured_only(self):
        if self.normalization_applied:
            if (
                not self.options.normalize_audio
                or self.input_volume != 1
                or self.voice_rms is None
                or self.voice_rms < 0.0005
                or self.sample_peak is None
                or self.measured_voice_us < 250_000
                or self.normalization_reason not in {"applied", "peak_limited"}
            ):
                raise ValueError("Normalization requires measured voice and unchanged manual gain")
            if self.sample_peak * 10 ** (self.gain_db / 20) > 0.880001:
                raise ValueError("Normalization exceeds measured sample-peak headroom")
        if self.noise_removal_applied:
            if (
                not self.options.reduce_noise
                or self.noise_reason != "applied"
                or self.noise_floor_dbfs is None
                or self.noise_rms is None
                or self.noise_flatness is None
                or self.noise_flatness < 0.3
                or self.voice_rms is None
                or self.measured_noise_us < 500_000
                or self.voice_rms < self.noise_rms * 3
            ):
                raise ValueError("Denoise requires bounded measured broadband noise evidence")
        elif self.noise_floor_dbfs is not None:
            raise ValueError("Inactive denoise must not carry executable parameters")
        return self
