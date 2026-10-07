"""Verify local optional model bundles without downloads or credentials."""
import hashlib
import json
from pathlib import Path

LINUX_BINARY_SHA256 = "70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da"
MODEL_SHA256 = "c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616"
BINARY_SHA = "5c256556195216ddfca103073b0fd37e33e154c8aa40666775fcae8d6a6580b4"
MODEL_FILES = {"flownet.bin": "f334ed2260149ce0188a6dcf049844e8b0cdd912e01cbcfb63553157d2508958", "flownet.param": "724569596bcd1e7b9fa50455c604777ebed99746d2ef40aa86e31b5725f1053c"}
RESTORATION_SHA = "4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1"
MODEL_SHA = "7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69"
SAM_SOURCE_MANIFEST_SHA = "2351eca049dd08bd4c4d93c553192d1411d814ee8877227795dcad85f3f66994"


def _verify(path, checksum, maximum):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= maximum:
        raise ValueError("Invalid local runtime file")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError("Local runtime checksum mismatch")


def runtime_environment(configuration):
    content = Path(configuration).read_bytes()
    if len(content) > 16_384:
        raise ValueError("Runtime configuration exceeds limit")
    value = json.loads(content)
    if value.get("version") != "studio-local-professional-v1" or set(value) - {"version", "audio_runtime", "sam2_bundle", "restoration_models", "rife_bundle"}:
        raise ValueError("Unsupported runtime configuration")
    environment = {"STUDIO_PROFESSIONAL_ENABLED": "true"}
    if directory := value.get("audio_runtime"):
        root = Path(directory).resolve()
        binary, model = root / "deep-filter-linux", root / "DeepFilterNet3_onnx.tar.gz"
        _verify(binary, LINUX_BINARY_SHA256, 40 * 1024**2)
        _verify(model, MODEL_SHA256, 10 * 1024**2)
        environment.update(STUDIO_AUDIO_RUNTIME_HOST_PATH=root.as_posix(), STUDIO_DEEPFILTER_ENABLED="true",
                           STUDIO_DEEPFILTER_BINARY_PATH="/professional/audio/" + binary.relative_to(root).as_posix(),
                           STUDIO_DEEPFILTER_MODEL_PATH="/professional/audio/" + model.relative_to(root).as_posix(),
                           STUDIO_DEEPFILTER_BINARY_SHA256=LINUX_BINARY_SHA256, STUDIO_DEEPFILTER_MODEL_SHA256=MODEL_SHA256)
    if directory := value.get("sam2_bundle"):
        root = Path(directory).resolve()
        _verify(root / "manifest.json", SAM_SOURCE_MANIFEST_SHA, 100_000)
        digest = SAM_SOURCE_MANIFEST_SHA
        records = json.loads((root / "manifest.json").read_bytes())
        for record in records:
            if record.get("path", "").startswith("source/sam2/"):
                relative = Path(record["path"])
                if ".." in relative.parts or relative.is_absolute():
                    raise ValueError("Invalid source bundle path")
                _verify(root / relative, record["sha256"], 2 * 1024**2)
        _verify(root / "sam2.1_hiera_tiny.pt", MODEL_SHA, 160 * 1024**2)
        environment.update(STUDIO_SAM2_BUNDLE_HOST_PATH=root.as_posix(), STUDIO_SAM2_ENABLED="true",
                           STUDIO_SAM2_MODEL_SHA256=MODEL_SHA, STUDIO_SAM2_SOURCE_MANIFEST_SHA256=digest)
    if directory := value.get("restoration_models"):
        root = Path(directory).resolve()
        _verify(root / "RealESRGAN_x4plus.pth", RESTORATION_SHA, 70 * 1024**2)
        environment.update(STUDIO_RESTORATION_MODELS_HOST_PATH=root.as_posix(), STUDIO_REALESRGAN_ENABLED="true",
                           STUDIO_REALESRGAN_MODEL_SHA256=RESTORATION_SHA)
    if directory := value.get("rife_bundle"):
        root = Path(directory).resolve()
        _verify(root / "rife_linux/rife-ncnn-vulkan", BINARY_SHA, 16 * 1024**2)
        for name, checksum in MODEL_FILES.items():
            _verify(root / "rife-v4.6" / name, checksum, 12 * 1024**2)
        environment.update(STUDIO_RIFE_MODELS_HOST_PATH=root.as_posix(), STUDIO_RIFE_ENABLED="true", STUDIO_RIFE_BINARY_SHA256=BINARY_SHA)
    return environment
