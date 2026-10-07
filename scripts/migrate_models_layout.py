"""Bring the prepared model bundles into the models root (docs/MODELS.md) without copying,
moving or deleting anything.

Dry run (default): for every catalog file found in the bundle folders named by
``config/local-professional.json`` and ``config/local-visual-models.txt``, checks its SHA-256 and
prints where it would appear in the models root.

``--apply``: creates those entries as hard links (same disk, no extra space), never replacing a
different existing file, then points the two configuration files at the new folders. The previous
configuration files are kept next to them as ``*.before-models-layout``. The original bundle
folders stay untouched, so going back is restoring those two files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from workers.model_manager.catalog import catalog  # noqa: E402

# Professional runtime key → catalog folder (the bundle layout already matches the catalog paths).
PROFESSIONAL = {"audio_runtime": "deepfilter", "sam2_bundle": "sam2", "restoration_models": "realesrgan",
                "rife_bundle": "rife"}
BACKUP_SUFFIX = ".before-models-layout"


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sources(config_dir: Path) -> dict[str, Path]:
    """Catalog folder → bundle folder currently configured for the launcher."""
    found = {}
    professional = config_dir / "local-professional.json"
    if professional.is_file():
        value = json.loads(professional.read_text(encoding="utf-8"))
        for key, folder in PROFESSIONAL.items():
            if value.get(key):
                found[folder] = Path(value[key])
    visual = config_dir / "local-visual-models.txt"
    if visual.is_file():
        found["visual"] = Path(visual.read_text(encoding="utf-8").strip())
    return found


def plan(models_root: Path, bundles: dict[str, Path]) -> dict:
    links, present, conflicts, missing = [], [], [], []
    for entry in catalog().values():
        bundle = bundles.get(entry.folder)
        if bundle is None:
            continue
        for item in entry.files:
            relative = PurePosixPath(item.path)
            source = bundle.joinpath(*relative.parts[1:])
            target = models_root.joinpath(*relative.parts)
            if not source.is_file() or source.is_symlink():
                missing.append(item.path)
                continue
            if source.stat().st_size != item.bytes or _digest(source) != item.sha256:
                conflicts.append({"path": item.path, "reason": "source_differs_from_catalog"})
                continue
            if target.exists() or target.is_symlink():
                if not target.is_symlink() and target.is_file() and os.path.samefile(source, target):
                    present.append(item.path)
                elif not target.is_symlink() and target.is_file() and target.stat().st_size == item.bytes and _digest(target) == item.sha256:
                    present.append(item.path)
                else:
                    conflicts.append({"path": item.path, "reason": "different_file_in_models_root"})
                continue
            links.append({"path": item.path, "source": str(source), "bytes": item.bytes})
    # The launcher also checks the visual bundle's own manifest.
    if "visual" in bundles and (bundles["visual"] / "manifest.json").is_file():
        target = models_root / "visual" / "manifest.json"
        if not target.exists():
            links.append({"path": "visual/manifest.json", "source": str(bundles["visual"] / "manifest.json"), "bytes": 0})
    return {"links": links, "present": present, "conflicts": conflicts, "missing": missing}


def apply(models_root: Path, result: dict, config_dir: Path, bundles: dict[str, Path]) -> None:
    for link in result["links"]:
        target = models_root / Path(*PurePosixPath(link["path"]).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(link["source"], target)  # same disk only: never a copy
    professional = config_dir / "local-professional.json"
    if professional.is_file():
        value = json.loads(professional.read_text(encoding="utf-8"))
        backup = professional.with_name(professional.name + BACKUP_SUFFIX)
        if not backup.exists():
            backup.write_bytes(professional.read_bytes())
        for key, folder in PROFESSIONAL.items():
            if value.get(key):
                value[key] = str((models_root / folder).resolve())
        professional.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    visual = config_dir / "local-visual-models.txt"
    if visual.is_file() and "visual" in bundles:
        backup = visual.with_name(visual.name + BACKUP_SUFFIX)
        if not backup.exists():
            backup.write_bytes(visual.read_bytes())
        visual.write_text(str((models_root / "visual").resolve()), encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models-root", type=Path, default=ROOT / "models-cache")
    parser.add_argument("--config-dir", type=Path, default=ROOT / "config")
    parser.add_argument("--apply", action="store_true", help="Create the hard links and update the configuration.")
    arguments = parser.parse_args(argv)
    models_root = arguments.models_root.resolve()
    if not models_root.is_dir():
        print("MODELS_ROOT_MISSING: crie a pasta de modelos primeiro.")
        return 2
    bundles = sources(arguments.config_dir)
    result = plan(models_root, bundles)
    print(json.dumps({"models_root": str(models_root), "bundles": {k: str(v) for k, v in bundles.items()},
                      "links": len(result["links"]), "already_present": len(result["present"]),
                      "conflicts": result["conflicts"], "missing_in_bundles": result["missing"][:20],
                      "bytes_linked": sum(link["bytes"] for link in result["links"])}, indent=2))
    if result["conflicts"]:
        print("Nada foi alterado: há arquivos diferentes do catálogo.")
        return 1
    if not arguments.apply:
        print("Prévia apenas. Execute com --apply para criar as ligações e atualizar a configuração.")
        return 0
    try:
        apply(models_root, result, arguments.config_dir, bundles)
    except OSError as error:
        print(f"MODELS_LINK_FAILED: {type(error).__name__}. Os arquivos originais não foram alterados.")
        return 1
    print("Pasta de modelos unificada; configuração anterior guardada com o sufixo", BACKUP_SUFFIX)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
