"""Approved ComfyUI workflows, built in code from typed parameters (API graph format).

The user supplies a plain-text prompt, a duration and an owned image; resolution, steps,
sampler, model files and the node graph are fixed here. ``REQUIRED_INPUTS`` lists every node
input the builders set, so the contract test can check them against the real ComfyUI version.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

NEGATIVE = "blurry, distorted, watermark, text, subtitles, low quality, artifacts"


def _plain(value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 or c in "{}<>\\" for c in value):
        raise ValueError("Expected plain text without markup")
    return value.strip()


class GenerationParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    prompt: Annotated[str, Field(min_length=3, max_length=300)]
    duration_s: Literal[2, 3, 4] = 3
    seed: int = Field(ge=0, le=2**31 - 1)

    _plain = field_validator("prompt")(_plain)


def _frames(seconds: int, fps: int, multiple: int) -> int:
    """Frame count accepted by the model: ``multiple * n + 1``."""
    return multiple * round(seconds * fps / multiple) + 1


def _video_tail(images_ref, fps: int, prefix: str) -> dict:
    return {
        "90": {"class_type": "CreateVideo", "inputs": {"images": images_ref, "fps": fps}},
        "91": {"class_type": "SaveVideo", "inputs": {"video": ["90", 0], "filename_prefix": prefix,
                                                     "format": "mp4", "codec": "h264"}},
    }


def wan22_ti2v(parameters: GenerationParameters, image: str, models: dict) -> dict:
    """Wan 2.2 TI2V 5B, image → video, portrait, 24 fps."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": models["diffusion_models"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": models["text_encoders"], "type": "wan"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": models["vae"]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": image}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": parameters.prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["2", 0]}},
        "7": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"vae": ["3", 0], "width": 704, "height": 1280,
                                                                  "length": _frames(parameters.duration_s, 24, 4),
                                                                  "batch_size": 1, "start_image": ["4", 0]}},
        "8": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "9": {"class_type": "KSampler", "inputs": {"model": ["8", 0], "seed": parameters.seed, "steps": 20, "cfg": 5.0,
                                                   "sampler_name": "uni_pc", "scheduler": "simple", "positive": ["5", 0],
                                                   "negative": ["6", 0], "latent_image": ["7", 0], "denoise": 1.0}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}},
        **_video_tail(["10", 0], 24, "studio/wan22"),
    }


def wan_vace_reference(parameters: GenerationParameters, image: str, models: dict) -> dict:
    """Wan 2.1 VACE 1.3B, reference image → video, portrait 480x832, 16 fps."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": models["diffusion_models"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": models["text_encoders"], "type": "wan"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": models["vae"]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": image}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": parameters.prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["2", 0]}},
        "7": {"class_type": "WanVaceToVideo", "inputs": {"positive": ["5", 0], "negative": ["6", 0], "vae": ["3", 0],
                                                         "width": 480, "height": 832,
                                                         "length": _frames(parameters.duration_s, 16, 4),
                                                         "batch_size": 1, "strength": 1.0, "reference_image": ["4", 0]}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "seed": parameters.seed, "steps": 20, "cfg": 6.0,
                                                   "sampler_name": "uni_pc", "scheduler": "simple", "positive": ["7", 0],
                                                   "negative": ["7", 1], "latent_image": ["7", 2], "denoise": 1.0}},
        "9": {"class_type": "TrimVideoLatent", "inputs": {"samples": ["8", 0], "trim_amount": ["7", 3]}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}},
        **_video_tail(["10", 0], 16, "studio/vace"),
    }


def ltxv_i2v(parameters: GenerationParameters, image: str, models: dict) -> dict:
    """LTX-Video 2B, image → video, portrait 512x768, 24 fps."""
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": models["checkpoints"]}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": models["text_encoders"], "type": "ltxv"}},
        "4": {"class_type": "LoadImage", "inputs": {"image": image}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": parameters.prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["2", 0]}},
        "7": {"class_type": "LTXVImgToVideo", "inputs": {"positive": ["5", 0], "negative": ["6", 0], "vae": ["1", 2],
                                                         "image": ["4", 0], "width": 512, "height": 768,
                                                         "length": _frames(parameters.duration_s, 24, 8),
                                                         "batch_size": 1, "strength": 1.0}},
        "8": {"class_type": "LTXVConditioning", "inputs": {"positive": ["7", 0], "negative": ["7", 1], "frame_rate": 24.0}},
        "9": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "seed": parameters.seed, "steps": 30, "cfg": 3.0,
                                                   "sampler_name": "euler", "scheduler": "simple", "positive": ["8", 0],
                                                   "negative": ["8", 1], "latent_image": ["7", 2], "denoise": 1.0}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["1", 2]}},
        **_video_tail(["10", 0], 24, "studio/ltxv"),
    }


BUILDERS = {"wan22_ti2v": wan22_ti2v, "wan_vace_reference": wan_vace_reference, "ltxv_i2v": ltxv_i2v}


def required_inputs(graph: dict) -> dict[str, set[str]]:
    """Node class → input names a graph sets, for the contract check against /object_info."""
    needed: dict[str, set[str]] = {}
    for node in graph.values():
        needed.setdefault(node["class_type"], set()).update(node["inputs"])
    return needed
