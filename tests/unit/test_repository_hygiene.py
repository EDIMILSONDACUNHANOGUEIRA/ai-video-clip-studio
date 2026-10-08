"""No credentials in the repository (docs/SECURITY.md). CI also runs gitleaks over the history; this
test catches the common key formats in the working tree on every run, offline."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "node_modules", ".next", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache",
             "models-cache", "media", "build", "dist", ".pnpm-store", ".pnpm-cache", ".playwright-results"}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4", ".mov", ".webm", ".wav", ".mp3", ".ttf",
                 ".otf", ".woff", ".woff2", ".onnx", ".bin", ".pt", ".pth", ".tflite", ".task", ".zip", ".gz"}
PATTERNS = {
    "Stripe secret key": re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}"),
    "Stripe test secret key": re.compile(r"\bsk_test_[0-9A-Za-z]{20,}"),
    "Stripe webhook secret": re.compile(r"\bwhsec_[0-9A-Za-z]{20,}"),
    "Resend API key": re.compile(r"\bre_[0-9A-Za-z]{8}_[0-9A-Za-z]{20,}"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[0-9A-Za-z]{36,}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}"),
    "Cloudflare Turnstile secret": re.compile(r"\b0x4AAAAAAA[0-9A-Za-z_-]{20,}"),
    "Private key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
}


def files():
    for path in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.is_file() and path.suffix.lower() not in SKIP_SUFFIXES and path.stat().st_size < 2 * 1024**2:
            yield path


def test_no_credentials_in_the_working_tree():
    found = []
    for path in files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name, pattern in PATTERNS.items():
            if pattern.search(text):
                found.append(f"{path.relative_to(ROOT)}: {name}")
    assert not found, "Remove the credentials (use the private .env): " + "; ".join(found)


def test_private_environment_files_are_ignored_and_the_example_has_no_values():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in gitignore and ".env.*" in gitignore and "!.env.example" in gitignore
    example = ROOT / ".env.example"
    if example.exists():
        for line in example.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if re.search(r"(SECRET|PASSWORD|_TOKEN|API_KEY)(_|$)", name) and not line.startswith("#"):
                assert value.strip() in {"", "''", '""'} or value.strip().startswith(("<", "change-me", "${")), name


def test_the_patterns_recognize_real_formats():
    samples = {"Stripe secret key": "sk_live_" + "A1" * 12, "Resend API key": "re_ABCdef12_" + "x" * 24,
               "AWS access key": "AKIA" + "ABCDEFGHIJKLMNOP", "Private key": "-----BEGIN " + "PRIVATE KEY-----"}
    for name, sample in samples.items():
        assert PATTERNS[name].search(sample), name
