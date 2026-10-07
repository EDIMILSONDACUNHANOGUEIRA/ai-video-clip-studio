from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from time import monotonic


class AnalysisError(Exception):
    def __init__(self, code: str, message: str = "Não foi possível analisar a mídia."):
        super().__init__(message)
        self.code = code


def positive_duration(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise AnalysisError("INVALID_MEDIA_DURATION")
    return value


def finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def interval(start: int, end: int, duration_us: int) -> None:
    if (
        not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or not 0 <= start < end <= duration_us
    ):
        raise AnalysisError("INVALID_MEDIA_INTERVAL")


@dataclass(frozen=True)
class Budget:
    deadline: float
    cancelled: Callable[[], bool] | None = None

    @classmethod
    def start(cls, seconds: float = 120.0, cancelled=None):
        if (
            not isinstance(seconds, (int, float))
            or isinstance(seconds, bool)
            or not isfinite(seconds)
            or seconds <= 0
        ):
            raise AnalysisError("INVALID_ANALYSIS_BUDGET")
        return cls(monotonic() + seconds, cancelled)

    def check(self) -> None:
        if self.cancelled is not None and self.cancelled():
            raise AnalysisError("ANALYSIS_CANCELLED")
        if monotonic() >= self.deadline:
            raise AnalysisError("ANALYSIS_TIMEOUT")
