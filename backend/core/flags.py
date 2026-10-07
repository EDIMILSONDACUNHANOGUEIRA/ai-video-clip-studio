"""Switches read by optional bindings that never load the full settings object."""

import os

OFF = {"0", "false", "no", "off"}


def env_enabled(name: str, default: bool = True) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in OFF
