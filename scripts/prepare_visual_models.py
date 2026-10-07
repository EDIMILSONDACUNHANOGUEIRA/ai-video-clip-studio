"""Explicit download of three pinned public weights into a NEW directory only.

No inference, credentials, user media, implicit Hub downloads or overwrite.
An interrupted download remains untrusted; only a complete manifest is usable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import urllib.request
from pathlib import Path

REVISION = "1a25a446712ba5ee05982a381eed697ef9b435cf"
MODELS = (
    {
        "name": "openclip.safetensors",
        "url": f"https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/resolve/{REVISION}/open_clip_model.safetensors",
        "sha256": "ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6",
        "bytes": 605143316,
        "license": "MIT",
        "model_card": "https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K",
    },
    {
        "name": "face.tflite",
        "url": "https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite",
        "sha256": "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f",
        "bytes": 229746,
        "license": "Apache-2.0",
        "model_card": "https://storage.googleapis.com/mediapipe-assets/MediaPipe%20BlazeFace%20Model%20Card%20(Short%20Range).pdf",
    },
    {
        "name": "pose.task",
        "url": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
        "sha256": "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a",
        "bytes": 5777746,
        "license": "Apache-2.0",
        "model_card": "https://storage.googleapis.com/mediapipe-assets/Model%20Card%20BlazePose%20GHUM%203D.pdf",
    },
)


def prepare(destination: Path):
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    measured = []
    for model in MODELS:
        started = time.monotonic()
        digest, size = hashlib.sha256(), 0
        request = urllib.request.Request(model["url"], headers={"User-Agent": "ClipStudio-model-setup/1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            if not response.url.startswith("https://"):
                raise ValueError("Model transport must use HTTPS")
            with (destination / model["name"]).open("xb") as output:
                while chunk := response.read(1024**2):
                    size += len(chunk)
                    if size > model["bytes"] or time.monotonic() - started > 2400:
                        raise ValueError("Model download exceeded its bounds")
                    digest.update(chunk)
                    output.write(chunk)
        if size != model["bytes"] or digest.hexdigest() != model["sha256"]:
            raise ValueError("Downloaded model failed integrity verification")
        measured.append({**model, "download_seconds": round(time.monotonic() - started, 3)})
        print(f"Verified {model['name']}: {size} bytes", flush=True)
    manifest = {"version": "visual-models-v1", "complete": True, "models": measured}
    with (destination / "manifest.json").open("x", encoding="utf-8") as output:
        json.dump(manifest, output, indent=2)
    # This contains only public model identity / paths, never application secrets.
    with (destination / "visual-models.env").open("x", encoding="utf-8") as output:
        output.write(f"STUDIO_VISUAL_MODELS_HOST_PATH={destination.as_posix()}\n")
        for variable, model in zip(
            ("OPENCLIP", "MEDIAPIPE_FACE", "MEDIAPIPE_POSE"), MODELS, strict=True
        ):
            output.write(f"STUDIO_{variable}_MODEL_SHA256={model['sha256']}\n")
    print(f"VISUAL_MODEL_DIRECTORY {destination}", flush=True)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--download", action="store_true", help="Explicitly authorize public weight download")
    arguments = parser.parse_args()
    if not arguments.download:
        parser.error("Pass --download to prepare weights; runtime never downloads them")
    try:
        prepare(arguments.destination)
    except (OSError, ValueError):
        print("VISUAL_MODEL_PREPARATION_FAILED: no complete manifest; existing files preserved")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
