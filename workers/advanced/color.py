"""Real OCIO CPU transforms and a matching generated FFmpeg cube, entirely local.

The explicit interchange space is SDR Rec.709 primaries / BT.1886 gamma 2.4,
display referred, RGB full range. This is not an inferred camera/log/HDR space.
Do not feed this transform an unknown transfer function or HDR without conversion.
"""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache

from backend.schemas.color import ColorPreviewResult, ColorProfile

CUBE_SIZE = 33
MAX_CUBE_BYTES = 2_000_000
_GAINS = {
    "neutral": (1.0, 1.0, 1.0),
    "warm": (1.035, 1.005, 0.96),
    "cool": (0.97, 1.005, 1.035),
    "cinematic": (1.015, 1.0, 0.975),
    "clean": (1.0, 1.0, 1.0),
    "natural": (1.01, 1.0, 0.99),
    "cinematic_soft": (1.012, 1.0, 0.985),
    "cold": (0.955, 1.0, 1.05),
    "product": (1.0, 1.0, 1.0),
    "podcast": (1.02, 1.0, 0.985),
    "vlog": (1.025, 1.005, 0.975),
    "vibrant": (1.01, 1.0, 1.015),
    "vintage": (1.035, 1.005, 0.945),
}
# Creative look per preset: (saturation multiplier, display-referred contrast).
# The original four presets have no look stage, so their cubes are unchanged.
_LOOKS = {
    "clean": (1.04, 1.04),
    "natural": (0.98, 1.0),
    "cinematic_soft": (0.92, 0.95),
    "cold": (0.97, 1.03),
    "product": (1.08, 1.06),
    "podcast": (0.97, 1.02),
    "vlog": (1.06, 1.02),
    "vibrant": (1.12, 1.04),
    "vintage": (0.88, 0.94),
}


class ColorUnavailable(RuntimeError):
    """Optional binding missing: the original renderer must retain its behavior."""


def _bindings():
    from backend.core.flags import env_enabled

    if not env_enabled("STUDIO_OCIO_ENABLED"):
        raise ColorUnavailable("OCIO_DISABLED")
    try:
        import PyOpenColorIO as ocio
    except ImportError:
        raise ColorUnavailable("OCIO_UNAVAILABLE") from None
    return ocio


def _processor(profile: ColorProfile):
    ocio = _bindings()
    config = ocio.Config.CreateRaw()
    group = ocio.GroupTransform()
    if profile == ColorProfile():
        group.appendTransform(ocio.MatrixTransform())
    else:
        # Input colorspace: display Rec.709 / BT.1886 to linear light.
        group.appendTransform(ocio.ExponentTransform(value=[2.4, 2.4, 2.4, 1.0]))
        gains = _GAINS[profile.preset]
        look_saturation, contrast = _LOOKS.get(profile.preset, (1.0, 1.0))
        saturation = min(1.5, max(0.5, profile.saturation * look_saturation))
        exposure = 2.0**profile.exposure_stops
        matrix = [0.0] * 16
        # Exposure, white balance gains and look saturation in linear light
        # (Rec.709 luma coefficients).
        for row in range(3):
            for col, luma in enumerate((0.2126, 0.7152, 0.0722)):
                matrix[row * 4 + col] = exposure * gains[row] * (
                    (1.0 - saturation) * luma
                    + (saturation if row == col else 0.0)
                )
        matrix[15] = 1.0
        group.appendTransform(ocio.MatrixTransform(matrix=matrix))
        group.appendTransform(ocio.RangeTransform(minInValue=0.0, maxInValue=1.0, minOutValue=0.0, maxOutValue=1.0))
        # Output colorspace: back to display Rec.709.
        group.appendTransform(ocio.ExponentTransform(value=[1 / 2.4, 1 / 2.4, 1 / 2.4, 1.0]))
        if contrast != 1.0:
            # Display-referred contrast around mid grey, then clamp to legal range.
            pivot = 0.5 * (1.0 - contrast)
            group.appendTransform(ocio.MatrixTransform(
                matrix=[contrast, 0, 0, 0, 0, contrast, 0, 0, 0, 0, contrast, 0, 0, 0, 0, 1],
                offset=[pivot, pivot, pivot, 0],
            ))
            group.appendTransform(ocio.RangeTransform(minInValue=0.0, maxInValue=1.0, minOutValue=0.0, maxOutValue=1.0))
    return config.getProcessor(group).getDefaultCPUProcessor()


def transform_rgb(profile: ColorProfile, pixels):
    """Transform a copy; original pixels are never modified. Max one 33^3 cube."""
    import numpy as np

    profile = ColorProfile.model_validate(profile)
    source = np.asarray(pixels, dtype=np.float32)
    if source.ndim != 2 or source.shape[1] != 3 or not 1 <= source.shape[0] <= CUBE_SIZE**3:
        raise ValueError("RGB_SHAPE_INVALID")
    if not np.isfinite(source).all() or float(source.min()) < 0 or float(source.max()) > 1:
        raise ValueError("RGB_RANGE_INVALID")
    result = source.copy(order="C")
    _processor(profile).applyRGB(result)
    if not np.isfinite(result).all():
        raise ValueError("OCIO_OUTPUT_INVALID")
    return np.clip(result, 0.0, 1.0)


@lru_cache(maxsize=16)
def _cube_cached(profile_json: str) -> bytes:
    profile = ColorProfile.model_validate_json(profile_json)
    grid = [
        (r / (CUBE_SIZE - 1), g / (CUBE_SIZE - 1), b / (CUBE_SIZE - 1))
        for b in range(CUBE_SIZE) for g in range(CUBE_SIZE) for r in range(CUBE_SIZE)
    ]
    transformed = transform_rgb(profile, grid)
    # No source paths, user names, arbitrary titles, or external config references.
    header = [
        'TITLE "Clip Studio OCIO Rec709 display"',
        f"# studio-color-v1 preset={profile.preset} gamma=2.4",
        f"LUT_3D_SIZE {CUBE_SIZE}",
        "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    content = ("\n".join(header + [f"{r:.9f} {g:.9f} {b:.9f}" for r, g, b in transformed]) + "\n").encode("ascii")
    if len(content) > MAX_CUBE_BYTES:
        raise ValueError("OCIO_CUBE_LIMIT")
    return content


def bake_color_cube(profile: ColorProfile) -> bytes:
    """In-memory owned LUT whitelist: fixed presets + bounded numerical controls.

    Caller may write bytes exclusively into its job workspace and add a lut3d
    filter there. Never substitute an arbitrary URL, file path, or OCIO config.
    """
    profile = ColorProfile.model_validate(profile)
    return _cube_cached(profile.model_dump_json())


def preview_color(profile: ColorProfile, pixels) -> ColorPreviewResult:
    if not 1 <= len(pixels) <= 64:
        raise ValueError("RGB_PREVIEW_LIMIT")
    values = transform_rgb(profile, pixels)
    return ColorPreviewResult(
        provider_version=_bindings().__version__, profile=profile,
        pixels=[tuple(float(c) for c in row) for row in values],
        lut_sha256=hashlib.sha256(bake_color_cube(profile)).hexdigest(),
        warnings=["SDR_REC709_DISPLAY_GAMMA_2_4_DECLARED", "UNKNOWN_LOG_HDR_INPUT_REQUIRES_CONVERSION"],
    )


def color_runtime_status() -> dict:
    try:
        ocio = _bindings()
        identity = transform_rgb(ColorProfile(), [[0.0, 0.5, 1.0]])
        available = all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(identity[0], (0.0, 0.5, 1.0), strict=True))
        return {"available": available, "provider": "opencolorio", "version": ocio.__version__, "presets": list(_GAINS), "space": "rec709_display", "transfer": "BT.1886_gamma_2.4", "cube_size": CUBE_SIZE}
    except ColorUnavailable as error:
        return {"available": False, "provider": "opencolorio", "reason": str(error)}
