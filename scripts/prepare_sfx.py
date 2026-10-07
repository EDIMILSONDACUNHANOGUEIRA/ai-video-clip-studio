"""Prepare original, quiet PCM accents locally; never download sound samples."""

import argparse
import hashlib
import io
import json
import math
import os
import struct
import sys
import wave
from pathlib import Path
from uuid import uuid4

SAMPLE_RATE = 48_000
GENERATOR = "studio-sfx-v1"
AUTHOR = "ClipStudio local synthesizer"
ORIGIN = (
    "Original procedural integer DSP generated locally by scripts/prepare_sfx.py (studio-sfx-v1)"
)
# Fixed integer table and integer interpolation keep WAV bytes portable/reproducible.
SINE = (
    0,
    3212,
    6393,
    9512,
    12539,
    15446,
    18204,
    20787,
    23170,
    25330,
    27245,
    28898,
    30273,
    31356,
    32137,
    32609,
    32767,
    32609,
    32137,
    31356,
    30273,
    28898,
    27245,
    25330,
    23170,
    20787,
    18204,
    15446,
    12539,
    9512,
    6393,
    3212,
    0,
    -3212,
    -6393,
    -9512,
    -12539,
    -15446,
    -18204,
    -20787,
    -23170,
    -25330,
    -27245,
    -28898,
    -30273,
    -31356,
    -32137,
    -32609,
    -32767,
    -32609,
    -32137,
    -31356,
    -30273,
    -28898,
    -27245,
    -25330,
    -23170,
    -20787,
    -18204,
    -15446,
    -12539,
    -9512,
    -6393,
    -3212,
)
SPECS = {
    "soft_impact": (240, 5, 5_243),
    "click": (65, 1, 3_932),
    "whoosh": (350, 140, 4_587),
}


class PreparationError(ValueError):
    """A fixed, non-sensitive CLI error; conflicting files remain untouched."""


def _sine(index: int, frequency: int) -> int:
    phase = index * frequency * 64 * 1024 // SAMPLE_RATE
    position, fraction = phase // 1024 % 64, phase % 1024
    return SINE[position] + (SINE[(position + 1) % 64] - SINE[position]) * fraction // 1024


def synthesize(asset_id: str) -> bytes:
    """Original mono PCM16, bounded peak and zero-valued first/last samples."""
    if asset_id not in SPECS:
        raise PreparationError("SFX_ID_INVALID")
    milliseconds, attack_ms, target_peak = SPECS[asset_id]
    count, attack = SAMPLE_RATE * milliseconds // 1000, SAMPLE_RATE * attack_ms // 1000
    seed, smooth, previous, samples = 0x6D2B79F5, 0, 0, []
    for index in range(count):
        seed = (1664525 * seed + 1013904223) & 0xFFFFFFFF
        noise = (seed >> 16) - 32768
        smooth += (noise - smooth) // 4
        if asset_id == "soft_impact":
            signal = (_sine(index, 150) * 3 + _sine(index, 65)) // 4
        elif asset_id == "click":
            signal = (_sine(index, 1100) + noise - previous) // 3
        else:
            signal = smooth
        previous = noise
        envelope = min(32767, index * 32767 // attack)
        release = (count - 1 - index) * 32767 // (count - 1 - attack)
        envelope = min(envelope, max(0, release))
        # A smooth quadratic decay avoids sustained tones and abrupt cutoffs.
        envelope = envelope * envelope // 32767
        samples.append(signal * envelope // 32767)
    peak = max(abs(value) for value in samples)
    samples = [value * target_peak // peak for value in samples]
    samples[0] = samples[-1] = 0
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(SAMPLE_RATE)
        stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buffer.getvalue()


def _measure(content: bytes) -> dict:
    with wave.open(io.BytesIO(content), "rb") as stream:
        samples = struct.unpack(f"<{stream.getnframes()}h", stream.readframes(stream.getnframes()))
        return {
            "duration_us": len(samples) * 1_000_000 // SAMPLE_RATE,
            "sample_rate": SAMPLE_RATE,
            "channels": 1,
            "pcm_bits": 16,
            "peak": round(max(abs(sample) for sample in samples) / 32768, 6),
            "rms": round(
                math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768, 6
            ),
        }


def generated_assets() -> tuple[dict, dict[str, bytes]]:
    """Return only original, algorithmically generated assets and provenance."""
    files, entries = {}, []
    for asset_id in SPECS:
        filename = f"deterministic_safe_{asset_id}.wav"
        content = synthesize(asset_id)
        files[filename] = content
        entries.append(
            {
                "id": asset_id,
                "file": filename,
                "sha256": hashlib.sha256(content).hexdigest(),
                "author": AUTHOR,
                "origin": ORIGIN,
                "license": "owned",
                "authorization_declared": True,
            }
        )
    return {"version": 1, "assets": entries}, files


def _check_path(path: Path) -> None:
    for component in (path, *path.parents):
        if component.is_symlink() or component.is_junction():
            raise PreparationError("SFX_SYMLINK_OR_JUNCTION_REJECTED")


def _read(path: Path, limit: int) -> bytes | None:
    _check_path(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > limit:
        raise PreparationError("SFX_EXISTING_FILE_CONFLICT")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise PreparationError("SFX_EXISTING_FILE_CONFLICT")
    return content


def _write_new(path: Path, content: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def prepare_sfx(
    destination: Path, *, write: bool = False, populate_empty_manifest: bool = False
) -> dict:
    """Default is read-only. Existing custom manifests/WAVs never get replaced.

    A known empty initializer can be populated only with the explicit extra flag.
    Partial files are retained on failure; identical assets are reused unchanged.
    """
    directory = Path(destination).absolute()
    _check_path(directory)
    if directory.exists() and not directory.is_dir():
        raise PreparationError("SFX_DESTINATION_INVALID")
    manifest, files = generated_assets()
    manifest_path = directory / "manifest.json"
    original = _read(manifest_path, 65_536)
    empty = False
    if original is not None:
        try:
            existing = json.loads(original)
        except (ValueError, UnicodeError):
            raise PreparationError("SFX_EXISTING_MANIFEST_CONFLICT") from None
        # Exact documents only: metadata/custom catalog entries cannot be lost.
        empty = (
            isinstance(existing, dict)
            and set(existing) == {"version", "assets"}
            and type(existing["version"]) is int
            and existing["version"] == 1
            and type(existing["assets"]) is list
            and not existing["assets"]
        )
        expected = json.dumps(existing, sort_keys=True) == json.dumps(manifest, sort_keys=True)
        if not expected and not (empty and populate_empty_manifest):
            raise PreparationError("SFX_EXISTING_MANIFEST_CONFLICT")
    assets = []
    for entry in manifest["assets"]:
        content = files[entry["file"]]
        existing = _read(directory / entry["file"], len(content))
        if existing is not None and existing != content:
            raise PreparationError("SFX_EXISTING_WAV_CONFLICT")
        assets.append(
            {
                "id": entry["id"],
                "file": entry["file"],
                "bytes": len(content),
                "sha256": entry["sha256"],
                "action": "reuse" if existing is not None else "create",
                **_measure(content),
            }
        )
    if write:
        directory.mkdir(parents=True, exist_ok=True)
        for entry in assets:
            path = directory / entry["file"]
            existing = _read(path, entry["bytes"])
            if existing is None:
                _write_new(path, files[entry["file"]])
            elif existing != files[entry["file"]]:
                raise PreparationError("SFX_EXISTING_WAV_CONFLICT")
        # Recheck before publication: concurrent catalog edits must not be lost.
        if _read(manifest_path, 65_536) != original:
            raise PreparationError("SFX_MANIFEST_CHANGED")
        encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if original is None:
            _write_new(manifest_path, encoded)
        elif empty:
            staged = directory / f"manifest.prepare-{uuid4().hex}.json"
            _write_new(staged, encoded)
            if _read(manifest_path, 65_536) != original:
                raise PreparationError("SFX_MANIFEST_CHANGED")
            os.replace(staged, manifest_path)
        for filename, content in files.items():
            if _read(directory / filename, len(content)) != content:
                raise PreparationError("SFX_FINAL_VERIFICATION_FAILED")
    return {
        "generator": GENERATOR,
        "dry_run": not write,
        "manifest_action": "create" if original is None else "populate_empty" if empty else "reuse",
        "assets": assets,
        "external_requests": 0,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--write", action="store_true", help="Criar os WAVs e publicar o catálogo local."
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="Somente conferir; padrão sem escrita."
    )
    parser.add_argument(
        "--populate-empty-manifest",
        action="store_true",
        help="Autorizar somente o catálogo inicial exatamente vazio.",
    )
    arguments = parser.parse_args(argv)
    try:
        report = prepare_sfx(
            arguments.destination,
            write=arguments.write,
            populate_empty_manifest=arguments.populate_empty_manifest,
        )
    except (PreparationError, OSError):
        print(
            "SFX_PREPARATION_REFUSED: destino conflitante ou indisponível; arquivos existentes e parciais foram preservados.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
