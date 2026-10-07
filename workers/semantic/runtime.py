"""Single bounded offline inference child. No request text or paths are logged."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import socket
import sys


def _deny_network():
    original = socket.socket

    class OfflineSocket(original):
        def __init__(self, family=socket.AF_INET, *args, **kwargs):
            if family in {socket.AF_INET, socket.AF_INET6}:
                raise OSError("Network disabled")
            super().__init__(family, *args, **kwargs)

    def denied(*_args, **_kwargs):
        raise OSError("Network disabled")

    socket.socket = OfflineSocket
    socket.create_connection = denied
    socket.getaddrinfo = denied


def infer(document):
    from workers.semantic.providers import (
        MAX_IMAGES,
        MAX_TEXTS,
        MODEL,
        OpenCLIPProvider,
        validate_image,
    )

    keys = {"model", "model_path", "model_sha256", "cpu_threads", "images", "texts"}
    if (
        not isinstance(document, dict)
        # "device" is set only by the GPU worker; absent means the original CPU path.
        or set(document) not in (keys, keys | {"device"})
        or document.get("device", "cpu") not in {"cpu", "cuda"}
        or document["model"] != MODEL
        or not isinstance(document["images"], list)
        or not isinstance(document["texts"], list)
        or len(document["images"]) > MAX_IMAGES
        or len(document["texts"]) > MAX_TEXTS
        or any(not isinstance(t, str) or not 1 <= len(t) <= 200 for t in document["texts"])
    ):
        raise ValueError("Invalid request")
    # Recheck the immutable local weights inside the child, before loading any tensors.
    provider = OpenCLIPProvider(
        document["model_path"],
        document["model_sha256"],
        cpu_threads=document["cpu_threads"],
    )
    images = [base64.b64decode(value, validate=True) for value in document["images"]]
    for content in images:
        validate_image(content)
    _deny_network()
    import open_clip
    import torch
    from PIL import Image

    device = document.get("device", "cpu")
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    torch.set_num_threads(provider.cpu_threads)
    torch.set_num_interop_threads(1)
    Image.MAX_IMAGE_PIXELS = 4_194_304
    model, _, preprocess = open_clip.create_model_and_transforms(
        MODEL,
        pretrained=str(provider.path),
        device=device,
        precision="fp32",
        pretrained_image=False,
        pretrained_text=False,
        weights_only=True,
    )
    model.eval()
    tokenizer = open_clip.get_tokenizer(MODEL)
    encoded_images, encoded_texts = [], []
    with torch.inference_mode():
        # Small batches bound peak memory; deterministic preprocessing does not augment.
        for offset in range(0, len(images), 4):
            tensors = []
            for content in images[offset : offset + 4]:
                with Image.open(io.BytesIO(content)) as image:
                    if image.width > 2048 or image.height > 2048:
                        raise ValueError("Image dimensions exceed bound")
                    image.load()
                    tensors.append(preprocess(image.convert("RGB")))
            batch = torch.stack(tensors).to(device)
            encoded_images.extend(model.encode_image(batch, normalize=True).cpu().tolist())
        if document["texts"]:
            tokens = tokenizer(document["texts"]).to(device)
            encoded_texts = model.encode_text(tokens, normalize=True).cpu().tolist()
    return {"images": encoded_images, "texts": encoded_texts}


def main():
    try:
        raw = sys.stdin.buffer.read(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("Input exceeds bound")
        request = json.loads(raw)
        # Suppress third-party progress, paths and exception text, even on model failure.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = infer(request)
        sys.stdout.write(json.dumps(result, allow_nan=False, separators=(",", ":")))
        return 0
    except Exception:
        sys.stdout.write('{"error":"OPENCLIP_RUNTIME_UNAVAILABLE"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
