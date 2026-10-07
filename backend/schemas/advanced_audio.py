"""Optional local audio evidence; anonymous speaker labels are not identities."""

from typing import Literal

from pydantic import Field, model_validator

from backend.schemas.editing import StrictModel


class SpeakerTurn(StrictModel):
    start_us: int = Field(ge=0, le=14_400_000_000)
    end_us: int = Field(gt=0, le=14_400_000_000)
    speaker: str = Field(pattern=r"^speaker_[0-9]{2}$")

    @model_validator(mode="after")
    def interval(self):
        if self.start_us >= self.end_us:
            raise ValueError("Speaker turn must have positive duration")
        return self


class SpeakerAnalysis(StrictModel):
    version: Literal["anonymous-speakers-v1"] = "anonymous-speakers-v1"
    available: bool = False
    provider: Literal["pyannote_local", "unavailable", "disabled"] = "unavailable"
    source_start_us: int = Field(ge=0, le=14_400_000_000)
    source_end_us: int = Field(gt=0, le=14_400_000_000)
    turns: list[SpeakerTurn] = Field(default_factory=list, max_length=1000)
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    warnings: list[str] = Field(default_factory=list, max_length=16)
    identity_available: Literal[False] = False
    face_voice_association_available: Literal[False] = False

    @model_validator(mode="after")
    def canonical(self):
        if self.source_start_us >= self.source_end_us:
            raise ValueError("Invalid source window")
        if any(not self.source_start_us <= t.start_us < t.end_us <= self.source_end_us for t in self.turns):
            raise ValueError("Turn outside canonical source window")
        if any(a.start_us > b.start_us for a, b in zip(self.turns, self.turns[1:], strict=False)):
            raise ValueError("Turns must be chronological")
        if self.available:
            if self.provider != "pyannote_local" or self.model_sha256 is None:
                raise ValueError("Available diarization requires verified local provenance")
        elif self.turns or self.model_sha256 is not None:
            raise ValueError("Unavailable diarization must not invent turns or provenance")
        return self


class VoiceEnhancementReport(StrictModel):
    version: Literal["deepfilter-voice-v1"] = "deepfilter-voice-v1"
    applied: bool = False
    provider: Literal["deepfilter_rust", "disabled", "unavailable"] = "unavailable"
    reason: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    binary_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sample_rate: Literal[48000] = 48000
    channels: int = Field(ge=1, le=2)
    frames: int = Field(gt=0, le=5_760_000)
    attenuation_limit_db: Literal[12] = 12
    delay_compensated: bool = False
    input_rms: float = Field(ge=0, le=1, allow_inf_nan=False)
    output_rms: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    output_peak: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    warnings: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def verified(self):
        if self.applied and (
            self.provider != "deepfilter_rust" or self.reason != "applied"
            or not all((self.output_sha256, self.model_sha256, self.binary_sha256))
            or not self.delay_compensated or self.output_rms is None or self.output_peak is None
        ):
            raise ValueError("Enhancement requires verified output and model provenance")
        if not self.applied and self.output_sha256 is not None:
            raise ValueError("Fallback must not expose an enhanced output")
        return self
