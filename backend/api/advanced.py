"""Authenticated configuration view; does not claim inference has run."""
from importlib.util import find_spec
from uuid import UUID

from fastapi import Depends

from backend.api.security import current_user


def register_advanced_routes(app, settings):
    @app.get("/v1/advanced/runtime")
    def professional_runtime(owner: UUID = Depends(current_user)):
        offline = settings.advanced_offline_verified
        return {
            "version": "professional-runtime-v1",
            "scope": "configuration_only",
            "features": {
                "voice_enhancement": {"configured": bool(settings.deepfilter_enabled and settings.audio_offline_verified and settings.deepfilter_binary_path and settings.deepfilter_model_path)},
                "speaker_analysis": {"configured": bool(settings.diarization_enabled and settings.pyannote_model_directory and settings.audio_offline_verified), "reason": "local_weights_required" if not settings.pyannote_model_directory else "local_model_verification_required"},
                "color": {"configured": settings.ocio_enabled and find_spec("PyOpenColorIO") is not None},
                "timeline": {"configured": settings.otio_enabled and find_spec("opentimelineio") is not None},
                "quality_review": {"configured": settings.professional_quality_enabled},
                "thumbnails": {"configured": settings.professional_thumbnails_enabled},
                "object_tracking": {"configured": bool(settings.advanced_tracking_enabled and offline)},
                "segmentation": {"configured": bool(settings.sam2_enabled and offline and settings.sam2_model_path and settings.sam2_source_root)},
                "upscale": {"configured": bool(settings.realesrgan_enabled and offline and settings.realesrgan_model_path)},
                "interpolate": {"configured": bool(settings.rife_enabled and offline and settings.rife_binary_path and settings.rife_model_directory)},
            },
        }
