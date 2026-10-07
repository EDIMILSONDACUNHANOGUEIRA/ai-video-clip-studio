"""Small, administrator-managed WAV catalog. No downloads or client paths."""

import hashlib
import json
import wave
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class LocalSound:
    path: Path
    checksum: str
    duration_us: int
    attribution: dict


class LocalSoundLibrary:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def resolve(self, asset_id: str, expected_checksum: str | None = None):
        """Unavailable/invalid/unlicensed assets are an optional-effect fallback."""
        if asset_id not in {"soft_impact", "click", "whoosh"}:
            return None
        try:
            manifest = self.root / "manifest.json"
            if manifest.resolve().parent != self.root or manifest.stat().st_size > 65536:
                return None
            document = json.loads(manifest.read_text(encoding="utf-8"))
            if document.get("version") != 1 or not isinstance(document.get("assets"), list):
                return None
            if len(document["assets"]) > 32:
                return None
            matches = [a for a in document["assets"] if a.get("id") == asset_id]
            if len(matches) != 1:
                return None
            item = matches[0]
            if (
                item.get("authorization_declared") is not True
                or item.get("license") not in {"CC0-1.0", "CC-BY-4.0", "owned"}
                or any(
                    not isinstance(item.get(k), str) or not 1 <= len(item[k]) <= 500
                    for k in ("author", "origin", "license")
                )
            ):
                return None
            filename = item.get("file", "")
            if not isinstance(filename, str) or "\\" in filename or ":" in filename:
                return None
            relative = PurePosixPath(filename)
            if relative.is_absolute() or ".." in relative.parts:
                return None
            path = (self.root / filename).resolve()
            if not path.is_relative_to(self.root) or path.suffix.lower() != ".wav":
                return None
            if not 44 <= path.stat().st_size <= 5 * 1024**2:
                return None
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if checksum != item.get("sha256") or (
                expected_checksum and checksum != expected_checksum
            ):
                return None
            with wave.open(str(path), "rb") as stream:
                duration = stream.getnframes() * 1_000_000 // stream.getframerate()
                if (
                    stream.getcomptype() != "NONE"
                    or stream.getnchannels() not in {1, 2}
                    or not 8000 <= stream.getframerate() <= 96000
                    or not 10_000 <= duration <= 2_000_000
                ):
                    return None
                if len(stream.readframes(stream.getnframes())) != (
                    stream.getnframes() * stream.getnchannels() * stream.getsampwidth()
                ):
                    return None
            return LocalSound(
                path,
                checksum,
                duration,
                {
                    "asset_id": asset_id,
                    "sha256": checksum,
                    "duration_us": duration,
                    "author": item["author"],
                    "origin": item["origin"],
                    "license": item["license"],
                    "authorization_declared": True,
                },
            )
        except (OSError, ValueError, TypeError, AttributeError, KeyError, wave.Error, EOFError):
            return None
