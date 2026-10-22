"""Fails if an API key or private key appears in tracked files, results or logs.

    uv run python scripts/scan_secrets.py [paths...]     (default: git-tracked files + results/)

Checks generic key shapes and, exactly, the values present in .env (without printing them).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.secrets import known_secret_values  # noqa: E402

PATTERNS = {
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "google_aq_key": re.compile(r"\bAQ\.[0-9A-Za-z_\-]{40,}"),
    "anthropic_key": re.compile(r"sk-ant-[0-9A-Za-z_\-]{20,}"),
    "openai_key": re.compile(r"\bsk-(?:proj-)?[0-9A-Za-z]{32,}"),
}
SKIP_SUFFIXES = {".png", ".pdf", ".gz", ".zip"}


def files(args: list[str]) -> list[Path]:
    if args:
        out = []
        for a in args:
            p = Path(a)
            out += [f for f in p.rglob("*") if f.is_file()] if p.is_dir() else [p]
        return out
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    out = [ROOT / t for t in tracked]
    out += [f for f in (ROOT / "results").rglob("*") if f.is_file()]
    return sorted(set(out))


def scan(paths: list[Path]) -> list[tuple[str, str]]:
    secrets = known_secret_values()
    hits = []
    for f in paths:
        if f.suffix in SKIP_SUFFIXES or not f.exists() or f.name == ".env" or "contracts/lib" in str(f):
            continue
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        for name, pat in PATTERNS.items():
            if pat.search(text):
                hits.append((str(f.relative_to(ROOT) if f.is_relative_to(ROOT) else f), name))
        for s in secrets:
            if s in text:
                hits.append((str(f.relative_to(ROOT) if f.is_relative_to(ROOT) else f), "value_from_.env"))
    return hits


def main() -> int:
    hits = scan(files(sys.argv[1:]))
    for f, kind in hits:
        print(f"SECRET? {kind} in {f}")
    print("scan_secrets: " + ("FAILED" if hits else "OK") + f" ({len(hits)} hits)")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
