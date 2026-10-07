"""Explicit public-only download; no authentication or implicit HF cache."""

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workers.transcription.model import (  # noqa: E402
    LICENSE_URL,
    MODEL_BASE_URL,
    MODEL_ID,
    MODEL_REVISION,
    PINNED_FILES,
    TranscriptionError,
    verify_model,
)


def prepare(destination: Path) -> None:
    """Create a NEW directory only. Retain partial downloads on any failure."""
    try:
        directory = Path(destination).resolve(strict=False)
        # Python's Windows 0700 ACL can exclude the separately restricted worker.
        # Inherit the chosen workspace ACL there; Unix keeps owner-only permissions.
        directory.mkdir(parents=True, exist_ok=False, mode=0o777 if os.name == "nt" else 0o700)
        for name, (expected_size, expected_hash) in PINNED_FILES.items():
            url = LICENSE_URL if name == "LICENSE.openai-whisper" else f"{MODEL_BASE_URL}/{name}"
            # urllib does not load ~/.huggingface tokens or attach Authorization.
            request = Request(url, headers={"User-Agent": "AI-Video-Clip-Studio-model-prepare/1"})
            digest, total = hashlib.sha256(), 0
            descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                with urlopen(request, timeout=30) as response:
                    while block := response.read(1024 * 1024):
                        total += len(block)
                        if total > expected_size:
                            raise ValueError
                        output.write(block)
                        digest.update(block)
            if total != expected_size or digest.hexdigest() != expected_hash:
                raise ValueError
        manifest = {
            "schema_version": 1,
            "id": MODEL_ID,
            "revision": MODEL_REVISION,
            "license": "MIT",
            "prepared_at": datetime.now(UTC).isoformat(),
            "model_card_url": f"{MODEL_BASE_URL}/README.md",
            "upstream_license_url": LICENSE_URL,
            "files": {
                name: {"bytes": size, "sha256": checksum}
                for name, (size, checksum) in PINNED_FILES.items()
            },
        }
        descriptor = os.open(
            directory / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            json.dump(manifest, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
        verify_model(directory)
    except FileExistsError:
        raise TranscriptionError(
            "ASR_MODEL_EXISTS", "O destino já existe; nenhum arquivo foi sobrescrito."
        ) from None
    except Exception:
        raise TranscriptionError(
            "ASR_MODEL_DOWNLOAD", "Download público falhou; arquivos parciais foram preservados."
        ) from None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download explícito de modelo público fixado (~78 MB)."
    )
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("--destination", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        prepare(arguments.destination)
    except TranscriptionError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    print("Modelo local preparado e hashes verificados. Nenhum áudio foi enviado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
