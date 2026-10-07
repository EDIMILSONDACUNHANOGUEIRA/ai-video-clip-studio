"""Pacing analysis. The exports load on first use, so pure planning modules such as
``workers.pacing.smart_cut`` import without NumPy (the API image does not install it)."""

__all__ = ["AudioAnalyzer", "PacingEngine"]


def __getattr__(name):
    if name == "AudioAnalyzer":
        from workers.pacing.audio import AudioAnalyzer

        return AudioAnalyzer
    if name == "PacingEngine":
        from workers.pacing.engine import PacingEngine

        return PacingEngine
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
