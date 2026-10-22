"""Reproducibility metadata stored with every run."""
from __future__ import annotations

import hashlib
import json
import subprocess
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def config_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:16]


@lru_cache(maxsize=1)
def git_state() -> dict:
    def run(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(run("status", "--porcelain", "--untracked-files=no"))
    return {"git_commit": run("rev-parse", "HEAD"), "git_dirty": dirty}


@lru_cache(maxsize=1)
def package_versions() -> dict:
    out = {}
    for pkg in ("google-genai", "anthropic", "openai", "langgraph", "web3"):
        try:
            out[pkg] = version(pkg)
        except PackageNotFoundError:
            pass
    return out
