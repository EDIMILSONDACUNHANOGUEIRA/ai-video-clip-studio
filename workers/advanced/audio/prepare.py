"""Prepare integrity metadata for an owner-supplied pyannote local directory.

No network, license acceptance, credentials, extraction, deletion or overwrite.
"""

import argparse
import hashlib
import json
from pathlib import Path

from workers.advanced.audio.diarization import MAX_MODEL_PACK, verify_model_pack
from workers.advanced.audio.pyannote_worker import validate_pipeline_config
from workers.advanced.audio.runtime import file_digest


def prepare_pack(directory):
    directory = Path(directory)
    if not directory.is_absolute() or not directory.is_dir() or directory.is_symlink():
        raise ValueError("Expected supplied local speaker directory")
    manifest_path = directory / "studio-audio-manifest.json"
    if manifest_path.exists():
        raise ValueError("Integrity metadata exists; no file will be overwritten")
    validate_pipeline_config(directory)
    files, total = [], 0
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        digest = file_digest(path, maximum=MAX_MODEL_PACK)
        size = path.stat().st_size
        total += size
        if total > MAX_MODEL_PACK or len(files) >= 128:
            raise ValueError("Supplied pack exceeds bounded limits")
        files.append({"path": path.relative_to(directory).as_posix(), "sha256": digest, "bytes": size})
    if not files:
        raise ValueError("Missing supplied weights")
    payload = json.dumps({"version": 1, "provider": "pyannote-community-1",
                          "license": "CC-BY-4.0", "files": files}, sort_keys=True, indent=2).encode()
    # Metadata fingerprints supplied content; it does not authenticate origin,
    # grant a license or make a previously unknown model safe to deserialize.
    with manifest_path.open("xb") as stream:
        stream.write(payload)
    digest = hashlib.sha256(payload).hexdigest()
    verify_model_pack(directory, digest)
    return {"manifest_sha256": digest, "files": len(files), "bytes": total,
            "model_source_acceptance": "owner_supplied_not_verified_by_tool"}


def main():
    parser = argparse.ArgumentParser(description="Fingerprint supplied local community-1 pack")
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare_pack(Path(args.directory)), sort_keys=True))
    except (OSError, ValueError, ImportError):
        parser.exit(2, "Local speaker pack could not be verified; no model was downloaded.\n")


if __name__ == "__main__":
    main()
