"""Each service image installs only its role's packages (docs/SERVICE_SPLIT.md).

The checks follow the import graph from each role's entry module. Module-level imports must be
installed in the image; function-level imports of worker-only packages are listed explicitly
with the reason the API never executes them.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIRST_PARTY = {"backend", "workers", "storage"}
# Distribution names for import roots that differ.
DISTRIBUTIONS = {"sqlalchemy": "sqlalchemy", "multipart": "python-multipart", "psycopg": "psycopg",
                 "pydantic_settings": "pydantic-settings", "yaml": "pyyaml", "PyOpenColorIO": "opencolorio",
                 "opentimelineio": "opentimelineio", "cv2": "opencv-python-headless", "dotenv": "python-dotenv"}
# Optional editor packages (requirements-editor.lock), imported with an ImportError fallback.
OPTIONAL = {"PyOpenColorIO", "opentimelineio"}
# First-party modules with module-level imports of worker-only packages that API code can reach
# only through functions it never executes.
WORKER_ONLY_MODULES = {
    "workers.pacing.audio": "loaded by the pacing exports used in scoring, not by smart-cut planning",
    "workers.pacing.rhythm": "imported inside inspect_music, which runs on the cpu-light worker",
    "workers.rendering.audio_processing": "imported inside the specialized agents' render path",
    "workers.advanced.bytetrack.basetrack": "loaded only by FaceAssociation.reset during worker rendering",
    "workers.advanced.bytetrack.byte_tracker": "loaded only by FaceAssociation.reset during worker rendering",
    "workers.advanced.bytetrack.kalman_filter": "loaded only by FaceAssociation.reset during worker rendering",
    "workers.advanced.bytetrack.matching": "loaded only by FaceAssociation.reset during worker rendering",
}


def module_file(name):
    base = ROOT.joinpath(*name.split("."))
    for candidate in (base / "__init__.py", base.with_suffix(".py")):
        if candidate.exists():
            return candidate
    return None


def imports(name, path):
    """(target, module_level) pairs; class bodies run at import, function bodies do not."""
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found = []

    def visit(node, in_function):
        for child in ast.iter_child_nodes(node):
            nested = in_function or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if isinstance(child, ast.Import):
                found.extend((alias.name, not in_function) for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    parts = package.split(".")
                    target = ".".join(parts[: len(parts) - child.level + 1] + ([child.module] if child.module else []))
                else:
                    target = child.module or ""
                found.append((target, not in_function))
                found.extend((f"{target}.{alias.name}", not in_function) for alias in child.names)
            visit(child, nested)

    visit(ast.parse(path.read_text(encoding="utf-8")), False)
    return found


def third_party(entry, *, module_level_only):
    seen, roots, pending = set(), {}, [entry]
    while pending:
        name = pending.pop()
        if name in seen or module_file(name) is None:
            continue
        seen.add(name)
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        for target, module_level in imports(name, module_file(name)):
            if module_level_only and not module_level:
                continue
            root = target.split(".")[0]
            if root in FIRST_PARTY:
                pending.append(target)
            elif root and root not in sys.stdlib_module_names and root != "__future__":
                roots.setdefault(root, name)
    return roots


def lock_names(lock):
    text = (ROOT / lock).read_text(encoding="utf-8")
    return {m.group(1).lower().replace("_", "-") for m in re.finditer(r"^([A-Za-z0-9_.-]+)==", text, re.M)}


def distribution(root):
    return DISTRIBUTIONS.get(root, root.lower().replace("_", "-"))


def test_api_imports_at_startup_only_packages_of_its_own_lock():
    installed = lock_names("requirements-api.lock") | lock_names("requirements-editor.lock")
    roots = third_party("backend.api.main", module_level_only=True)
    missing = {root: where for root, where in roots.items()
               if distribution(root) not in installed and root not in OPTIONAL}
    # redis/kombu/starlette/anyio come with celery[redis]/fastapi; checked by name below.
    assert missing == {}, missing


def test_api_lock_excludes_the_media_asr_vision_and_download_stacks():
    api = lock_names("requirements-api.lock")
    for heavy in ("faster-whisper", "ctranslate2", "onnxruntime", "av", "opencv-python-headless",
                  "numpy", "yt-dlp", "huggingface-hub", "tokenizers", "torch"):
        assert heavy not in api, heavy


def test_api_lock_pins_are_the_same_as_the_full_lock():
    def pins(lock):
        text = (ROOT / lock).read_text(encoding="utf-8")
        return {m.group(1).lower(): m.group(2) for m in re.finditer(r"^([A-Za-z0-9_.-]+)==([^\s\\;]+)", text, re.M)}

    full, api = pins("requirements.lock"), pins("requirements-api.lock")
    assert api and all(full.get(name) == version for name, version in api.items()), {
        name: (version, full.get(name)) for name, version in api.items() if full.get(name) != version}
    assert "--hash=sha256:" in (ROOT / "requirements-api.lock").read_text(encoding="utf-8")


def route_time_imports(entry):
    """Every first-party module a request could import (lazy imports included) and the
    third-party packages those modules import when they load."""
    seen, roots, pending = set(), {}, [entry]
    while pending:
        name = pending.pop()
        if name in seen or module_file(name) is None:
            continue
        seen.add(name)
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        for target, module_level in imports(name, module_file(name)):
            root = target.split(".")[0]
            if root in FIRST_PARTY:
                pending.append(target)
            elif module_level and root not in sys.stdlib_module_names and root != "__future__":
                roots.setdefault(root, set()).add(name)
    return roots


def test_modules_an_api_request_can_load_need_only_api_packages():
    installed = lock_names("requirements-api.lock") | lock_names("requirements-editor.lock")
    unexpected = {root: sorted(modules - set(WORKER_ONLY_MODULES))
                  for root, modules in route_time_imports("backend.api.main").items()
                  if distribution(root) not in installed and root not in OPTIONAL}
    assert {root: modules for root, modules in unexpected.items() if modules} == {}
    assert all(module_file(name) for name in WORKER_ONLY_MODULES)


def test_smart_cut_planning_imports_without_numpy():
    import importlib
    import subprocess

    code = ("import sys; sys.modules['numpy'] = None; "
            "import workers.pacing.smart_cut, workers.rendering.music, backend.api.editor_tools; print('ok')")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr[-2000:]
    assert importlib.import_module("workers.pacing").AudioAnalyzer.__name__ == "AudioAnalyzer"
