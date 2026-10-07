"""Private SAM2 protocol: one trusted ROI / one sample; output only derivatives."""
import base64
import hashlib
import io
import json
import socket
import sys

from backend.schemas.advanced_visual import SegmentationReport, SubjectROI
from workers.advanced.segmentation import (
    MAX_JPEG_BYTES,
    MAX_OUTPUT_BYTES,
    MODEL_SHA,
    verify_sam_bundle,
)


def main():
    payload = sys.stdin.buffer.read(300_001)
    try:
        if len(payload) > 300_000:
            return 2
        value = json.loads(payload)
        if set(value) != {"configuration", "jpeg", "region", "time_us"}:
            return 2
        image_bytes = base64.b64decode(value["jpeg"], validate=True)
        if not 1 <= len(image_bytes) <= MAX_JPEG_BYTES or not image_bytes.startswith(b"\xff\xd8") or type(value["time_us"]) is not int or not 0 <= value["time_us"] <= 14_400_000_000:
            return 2
        roi = SubjectROI.model_validate(value["region"])
        configuration = value["configuration"]
        keys = {"model_path", "model_sha256", "source_root", "source_manifest_sha256", "cpu_threads"}
        # "device" is set only by the GPU worker; absent means the original CPU path.
        if set(configuration) not in (keys, keys | {"device"}) or configuration["model_sha256"] != MODEL_SHA or type(configuration["cpu_threads"]) is not int or not 1 <= configuration["cpu_threads"] <= 4:
            return 2
        device = configuration.get("device", "cpu")
        if device not in {"cpu", "cuda"}:
            return 2
        source = verify_sam_bundle(configuration["source_root"], configuration["source_manifest_sha256"])
        with open(configuration["model_path"], "rb") as stream:
            checkpoint = stream.read(160_000_001)
        if len(checkpoint) != 156_008_466 or hashlib.sha256(checkpoint).hexdigest() != MODEL_SHA:
            return 2
        def deny_network(*_, **__):
            raise OSError("SAM2_OFFLINE")
        socket.socket.connect = deny_network
        socket.socket.connect_ex = deny_network
        socket.socket.sendto = deny_network
        socket.create_connection = deny_network
        socket.getaddrinfo = deny_network
        sys.path.insert(0, str(source))
        import numpy as np
        import torch
        from PIL import Image
        from sam2.build_sam import build_sam2
        from sam2.sam2_image_predictor import SAM2ImagePredictor

        if device == "cuda" and not torch.cuda.is_available():
            return 2
        torch.set_num_threads(configuration["cpu_threads"])
        torch.set_num_interop_threads(1)
        with Image.open(io.BytesIO(image_bytes)) as image:
            if image.format != "JPEG" or image.width > 1280 or image.height > 1280 or image.width * image.height > 1_638_400:
                return 2
            rgb = np.asarray(image.convert("RGB")).copy()
        height, width = rgb.shape[:2]
        # Fixed verified builtin config, no CUDA extension or network; CUDA only on the GPU worker.
        model = build_sam2("configs/sam2.1/sam2.1_hiera_t.yaml", io.BytesIO(checkpoint), device=device, apply_postprocessing=False)
        del checkpoint
        predictor = SAM2ImagePredictor(model, max_hole_area=0, max_sprinkle_area=0)
        prompt = np.array([roi.x * width, roi.y * height, (roi.x + roi.width) * width, (roi.y + roi.height) * height], dtype=np.float32)
        with torch.inference_mode():
            predictor.set_image(rgb)
            masks, scores, _ = predictor.predict(box=prompt, multimask_output=False)
        mask = np.asarray(masks[0], dtype=bool)
        ratio = float(mask.mean())
        if mask.shape != (height, width) or not 0 < ratio < 1 or not np.isfinite(scores).all():
            return 2
        output = io.BytesIO()
        Image.fromarray(mask.astype("uint8") * 255).save(output, format="PNG")
        mask_bytes = output.getvalue()
        overlay = rgb.copy()
        overlay[mask] = (rgb[mask].astype(np.float32) * 0.6 + np.array([255, 60, 90]) * 0.4).astype("uint8")
        output = io.BytesIO()
        Image.fromarray(overlay).save(output, format="PNG")
        overlay_bytes = output.getvalue()
        report = SegmentationReport(available=True, time_us=value["time_us"], region=roi, width=width, height=height, mask_area_ratio=ratio, predicted_iou=float(np.clip(scores[0], 0, 1)), source_sample_sha256=hashlib.sha256(image_bytes).hexdigest(), model_sha256=MODEL_SHA, mask_sha256=hashlib.sha256(mask_bytes).hexdigest(), overlay_sha256=hashlib.sha256(overlay_bytes).hexdigest(), warnings=["SINGLE_SAMPLED_FRAME_NO_VIDEO_PROPAGATION", "MODEL_PREDICTED_IOU_NOT_VALIDATED_ACCURACY", "SOURCE_AND_BASE_EXPORT_UNCHANGED"])
        data = json.dumps({"report": report.model_dump(mode="json"), "mask_png": base64.b64encode(mask_bytes).decode(), "overlay_png": base64.b64encode(overlay_bytes).decode()}, allow_nan=False).encode()
        if len(data) > MAX_OUTPUT_BYTES:
            return 2
        sys.stdout.buffer.write(data)
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
