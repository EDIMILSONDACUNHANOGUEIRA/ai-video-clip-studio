"""Pinned public model provenance, verified before every local ASR process."""

import hashlib
import json
from pathlib import Path

from workers.rendering.media import MediaError

MODEL_ID = "Systran/faster-whisper-tiny"
MODEL_REVISION = "d90ca5fe260221311c53c58e660288d3deb8d356"
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MODEL_BASE_URL = f"https://huggingface.co/{MODEL_ID}/resolve/{MODEL_REVISION}"
LICENSE_URL = (
    "https://raw.githubusercontent.com/openai/whisper/"
    "86098128c0b4f24f0e2aa2994de830614b474227/LICENSE"
)
PINNED_FILES = {
    "model.bin": (75538270, "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1"),
    "config.json": (2249, "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8"),
    "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
    "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    "README.md": (1991, "29fb8444a02c1f133ab7e538525aa478ff68845964f21cf42500842b0e4a7b20"),
    "LICENSE.openai-whisper": (
        1063,
        "b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d",
    ),
}


class TranscriptionError(MediaError):
    """A public code and fixed message; never includes source text or paths."""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def verify_model(model_dir: Path) -> dict:
    try:
        directory = Path(model_dir).resolve(strict=True)
        manifest_path = directory / "manifest.json"
        if not directory.is_dir() or manifest_path.is_symlink():
            raise ValueError
        manifest_bytes = manifest_path.read_bytes()
        if len(manifest_bytes) > 32768:
            raise ValueError
        manifest = json.loads(manifest_bytes)
        if (
            manifest.get("schema_version") != 1
            or manifest.get("id") != MODEL_ID
            or manifest.get("revision") != MODEL_REVISION
            or manifest.get("license") != "MIT"
        ):
            raise ValueError
        for name, (size, checksum) in PINNED_FILES.items():
            path = directory / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
                raise ValueError
            expected = {"bytes": size, "sha256": checksum}
            if manifest.get("files", {}).get(name) != expected or file_sha256(path) != checksum:
                raise ValueError
        return {
            "id": MODEL_ID,
            "revision": MODEL_REVISION,
            "sha256": PINNED_FILES["model.bin"][1],
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "license": "MIT",
        }
    except (OSError, ValueError, TypeError, AttributeError):
        raise TranscriptionError(
            "ASR_MODEL_INVALID", "Modelo local ausente ou não verificado."
        ) from None
