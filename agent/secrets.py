"""API keys are read from the project's .env file and nowhere else.

Values are never printed, logged or written to results. `known_secret_values()` exists only so
that scripts/scan_secrets.py can check that no key leaked into an artifact.
"""
from __future__ import annotations

from pathlib import Path

from dotenv import dotenv_values

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
KEY_NAMES = ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "TESTNET_PRIVATE_KEY", "LLM_GATEWAY_API_KEY")


class MissingKey(RuntimeError):
    pass


def _values() -> dict[str, str]:
    if not ENV_PATH.exists():
        return {}
    return {k: (v or "").strip() for k, v in dotenv_values(ENV_PATH).items()}


def get_key(name: str) -> str:
    value = _values().get(name, "")
    if not value:
        raise MissingKey(f"{name} is not set in {ENV_PATH.name}")
    return value


def has_key(name: str) -> bool:
    return bool(_values().get(name))


def env_setting(name: str, default: str | None = None) -> str | None:
    """Non-secret settings (model names, caps) from .env."""
    v = _values().get(name)
    return v if v else default


def known_secret_values() -> list[str]:
    vals = _values()
    return [vals[k] for k in KEY_NAMES if vals.get(k) and len(vals[k]) >= 16]
