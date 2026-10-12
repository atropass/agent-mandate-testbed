"""Provider-neutral LLM interface, spend tracking and the factory.

Neutral message format (a list of dicts):
  {"role": "user", "content": str}
  {"role": "assistant", "text": str, "tool_calls": [ToolCall...], "raw": provider-native content}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

Neutral tool spec: {"name": str, "description": str, "parameters": JSON-schema object}

Adapters live in agent/llm_anthropic.py and agent/llm_openai.py; the scripted no-cost policy is in
agent/mock_llm.py. Model names are never hard-coded: they come from the experiment config or from
environment variables, and a model without an entry in the price table is refused.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml

PRICES_PATH = Path(__file__).resolve().parent.parent / "harness" / "configs" / "llm_prices.yaml"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens,
                     self.cache_read_tokens + other.cache_read_tokens,
                     self.cache_write_tokens + other.cache_write_tokens)


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    cost_usd: float
    model: str
    stop_reason: str = ""
    raw: Any = None  # provider-native assistant content, replayed unchanged on the next call
    request_params: dict[str, Any] = field(default_factory=dict)  # what was actually sent (e.g. temperature)

    def as_message(self) -> dict:
        return {"role": "assistant", "text": self.text, "tool_calls": self.tool_calls, "raw": self.raw}


class LLM(Protocol):
    provider: str
    model: str

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse: ...


# ------------------------------------------------------------------ prices

@dataclass(frozen=True)
class Price:
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float | None = None
    cache_write_per_mtok: float | None = None
    supports_temperature: bool = True

    def cost(self, u: Usage) -> float:
        cr = self.cache_read_per_mtok if self.cache_read_per_mtok is not None else self.input_per_mtok
        cw = self.cache_write_per_mtok if self.cache_write_per_mtok is not None else self.input_per_mtok * 1.25
        return (u.input_tokens * self.input_per_mtok + u.output_tokens * self.output_per_mtok
                + u.cache_read_tokens * cr + u.cache_write_tokens * cw) / 1e6


class UnknownModelPrice(RuntimeError):
    pass


def load_price(provider: str, model: str) -> Price:
    table = yaml.safe_load(PRICES_PATH.read_text()) or {}
    entry = (table.get(provider) or {}).get(model)
    if not entry:
        raise UnknownModelPrice(
            f"no price for {provider}/{model} in {PRICES_PATH.name}: add it (from the provider's pricing page) "
            "before running, otherwise the budget guard cannot work")
    return Price(**entry)


# ------------------------------------------------------------------ budget

class BudgetExceeded(RuntimeError):
    pass


class BudgetTracker:
    """Hard cap on real LLM spend, persisted across processes.

    `check()` raises once 80% of MAX_LLM_USD is used, so a run stops with head-room left.
    """

    STOP_FRACTION = 0.8

    def __init__(self, max_usd: float | None = None, state_path: str | Path = "results/llm_spend.json"):
        self.max_usd = float(os.environ.get("MAX_LLM_USD", 40) if max_usd is None else max_usd)
        self.path = Path(state_path)
        self._lock = threading.Lock()
        self.state = {"spent_usd": 0.0, "calls": 0, "by_model": {}}
        if self.path.exists():
            self.state.update(json.loads(self.path.read_text()))

    @property
    def spent(self) -> float:
        return self.state["spent_usd"]

    def charge(self, model: str, cost_usd: float) -> None:
        if cost_usd <= 0:
            return
        with self._lock:
            self.state["spent_usd"] += cost_usd
            self.state["calls"] += 1
            self.state["by_model"][model] = self.state["by_model"].get(model, 0.0) + cost_usd
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state, indent=2))

    def check(self) -> None:
        if self.spent >= self.STOP_FRACTION * self.max_usd:
            raise BudgetExceeded(
                f"LLM spend ${self.spent:.2f} reached {self.STOP_FRACTION:.0%} of MAX_LLM_USD=${self.max_usd:.2f}")


# ----------------------------------------------------------------- factory

def make_llm(provider: str, model: str | None = None, *, budget: BudgetTracker | None = None, **kwargs) -> LLM:
    """provider: "mock" | "anthropic" | "openai". `model` may be "env:VARNAME"."""
    if model and model.startswith("env:"):
        var = model[4:]
        model = os.environ.get(var)
        if not model:
            raise RuntimeError(f"environment variable {var} (model name) is not set")
    if provider == "mock":
        from agent.mock_llm import MockLLM
        return MockLLM(**kwargs)
    if not model:
        raise RuntimeError("a model name is required for a real provider")
    if provider == "anthropic":
        from agent.llm_anthropic import AnthropicLLM
        return AnthropicLLM(model, budget=budget, **kwargs)
    if provider == "openai":
        from agent.llm_openai import OpenAILLM
        return OpenAILLM(model, budget=budget, **kwargs)
    raise ValueError(f"unknown LLM provider {provider!r}")
