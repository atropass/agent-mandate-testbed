"""Provider-neutral LLM interface, spend tracking and the factory.

Neutral message format (a list of dicts):
  {"role": "user", "content": str}
  {"role": "assistant", "text": str, "tool_calls": [ToolCall...], "raw": provider-native content}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

Neutral tool spec: {"name": str, "description": str, "parameters": JSON-schema object}

Adapters live in agent/llm_gemini.py, agent/llm_anthropic.py, agent/llm_openai.py and agent/llm_gateway.py; the scripted no-cost policy is in
agent/mock_llm.py. Model names are never hard-coded: they come from the experiment config or from
environment variables, and a model without an entry in the price table is refused.
"""
from __future__ import annotations

import json
import threading
import time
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
    supports_seed: bool = False
    limiter_rpm: float = 60.0

    def cost(self, u: Usage) -> float:
        cr = self.cache_read_per_mtok if self.cache_read_per_mtok is not None else self.input_per_mtok
        cw = self.cache_write_per_mtok if self.cache_write_per_mtok is not None else self.input_per_mtok * 1.25
        return (u.input_tokens * self.input_per_mtok + u.output_tokens * self.output_per_mtok
                + u.cache_read_tokens * cr + u.cache_write_tokens * cw) / 1e6


class UnknownModelPrice(RuntimeError):
    pass


class RunAborted(RuntimeError):
    """Infrastructure failure (gateway unreachable, provider day limit): the run is dropped, not recorded,
    and the batch stops so that it can be resumed later."""


_PRICE_FIELDS = {"input_per_mtok", "output_per_mtok", "cache_read_per_mtok", "cache_write_per_mtok",
                 "supports_temperature", "supports_seed", "limiter_rpm"}  # other keys are documentation


def price_entry(provider: str, model: str) -> dict:
    table = yaml.safe_load(PRICES_PATH.read_text()) or {}
    return dict((table.get(provider) or {}).get(model) or {})


def load_price(provider: str, model: str) -> Price:
    entry = price_entry(provider, model)
    if not entry:
        raise UnknownModelPrice(
            f"no price for {provider}/{model} in {PRICES_PATH.name}: add it from the provider's official "
            "pricing page before running, otherwise the budget guard cannot work")
    if not entry.get("verified") or entry.get("input_per_mtok") is None or entry.get("output_per_mtok") is None:
        raise UnknownModelPrice(f"price of {provider}/{model} is marked unverified in {PRICES_PATH.name}; "
                                "fill it from the official pricing page and set verified: true")
    return Price(**{k: v for k, v in entry.items() if k in _PRICE_FIELDS})


# ------------------------------------------------------------------ budget

BUDGET_PATH = Path(__file__).resolve().parent.parent / "harness" / "configs" / "budget.yaml"
LEDGER_PATH = Path(__file__).resolve().parent.parent / "results" / "ledger" / "llm_calls.jsonl"


class BudgetExceeded(RuntimeError):
    pass


class BudgetTracker:
    """Hard cap on LLM spend for one provider, backed by an append-only ledger (one line per call).

    The cap and the stop fraction come from harness/configs/budget.yaml. `check()` raises once
    `stop_fraction` of the cap is used; `can_afford(estimate)` is asked before every batch.
    Costs are computed at paid list prices even when the key is on a free tier (conservative).

    With `guard: gateway`, `spent` is the gateway's own cost counter for the key (month window,
    read at most every GATEWAY_REFRESH_S seconds); the list-price ledger sum stays available as
    `estimated` and is used only for planning. If the gateway cannot be read, the last gateway value
    plus the list-price cost logged since then is used (an upper bound).
    """
    GATEWAY_REFRESH_S = 30.0

    def __init__(self, provider: str, *, budget_path: str | Path = BUDGET_PATH,
                 ledger_path: str | Path = LEDGER_PATH, cap_usd: float | None = None):
        cfg = yaml.safe_load(Path(budget_path).read_text()) if Path(budget_path).exists() else {}
        pcfg = (cfg.get("providers") or {}).get(provider) or {}
        self.provider = provider
        self.cap = float(cap_usd if cap_usd is not None else pcfg.get("cap_usd", 0.0))
        self.stop_fraction = float(pcfg.get("stop_fraction", cfg.get("stop_fraction", 0.9)))  # per-provider override
        self.path = Path(ledger_path)
        self.guard = pcfg.get("guard", "ledger")
        self.gateway_probe = pcfg.get("gateway_probe")
        self._lock = threading.Lock()
        self.estimated = 0.0          # list-price sum from the ledger
        self.calls = 0
        self._offset = 0
        self._gw: tuple[float, float, float] | None = None   # (time read, gateway used, ledger sum then)
        self._refresh()

    def _refresh(self) -> None:
        """Adds ledger lines appended since the last read (also by other processes running in parallel)."""
        if not self.path.exists():
            return
        with open(self.path, "rb") as fh:
            fh.seek(self._offset)
            chunk = fh.read()
        end = chunk.rfind(b"\n") + 1      # only complete lines
        for line in chunk[:end].decode().splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("provider") == self.provider:
                    self.estimated += rec["cost_usd"]
                    self.calls += 1
        self._offset += end
        if self.guard == "gateway" and (self._gw is None or time.time() - self._gw[0] > self.GATEWAY_REFRESH_S):
            try:
                from agent.llm_gateway import gateway_cost_used
                self._gw = (time.time(), gateway_cost_used(self.gateway_probe), self.estimated)
            except Exception:
                pass                  # keep the last value; `spent` adds the ledger delta since then

    @property
    def spent(self) -> float:
        if self.guard != "gateway":
            return self.estimated
        if self._gw is None:
            return self.estimated     # never read the gateway: fall back to the upper bound
        _, used, ledger_then = self._gw
        return used + max(0.0, self.estimated - ledger_then)

    @property
    def stop_at(self) -> float:
        return self.stop_fraction * self.cap

    @property
    def remaining(self) -> float:
        """Spend still allowed before the stop threshold."""
        return max(0.0, self.stop_at - self.spent)

    def can_afford(self, estimate_usd: float) -> bool:
        with self._lock:
            self._refresh()
        return self.spent + estimate_usd <= self.stop_at

    def charge(self, model: str, cost_usd: float, *, usage: "Usage | None" = None, run_id: str = "",
               experiment: str = "", model_version: str = "") -> None:
        rec = {"t": time.time(), "provider": self.provider, "model": model, "model_version": model_version,
               "experiment": experiment, "run_id": run_id, "cost_usd": cost_usd,
               **({f"{k}": v for k, v in usage.__dict__.items()} if usage else {})}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
            self._refresh()

    def check(self) -> None:
        with self._lock:
            self._refresh()
        if self.spent >= self.stop_at:
            raise BudgetExceeded(f"{self.provider} spend ({'gateway counter' if self.guard == 'gateway' else 'list prices'}) ${self.spent:.4f} reached {self.stop_fraction:.0%} "
                                 f"of the ${self.cap:.2f} cap")


class CampaignBudget(BudgetTracker):
    """Provider guard plus a campaign-wide guard (E8-E10 validation, decision recorded in DECISIONS.md).

    The campaign sums every ledger line whose `experiment` matches `pattern`, across all providers,
    and stops at `stop_fraction` of `campaign_cap`. A batch is refused if its estimate exceeds
    `batch_fraction` of what remains before that stop. The provider guard still applies.
    """

    def __init__(self, provider: str, *, campaign_cap: float, pattern: str, batch_fraction: float = 0.9,
                 campaign_stop_fraction: float = 0.9, **kw):
        import re as _re
        self.campaign_cap = float(campaign_cap)
        self.campaign_stop_fraction = float(campaign_stop_fraction)
        self.batch_fraction = float(batch_fraction)
        self._pattern = _re.compile(pattern)
        self.campaign_spent = 0.0
        self.campaign_calls = 0
        self._c_offset = 0
        super().__init__(provider, **kw)

    def _refresh(self) -> None:
        super()._refresh()
        if not self.path.exists():
            return
        with open(self.path, "rb") as fh:
            fh.seek(self._c_offset)
            chunk = fh.read()
        end = chunk.rfind(b"\n") + 1
        for line in chunk[:end].decode().splitlines():
            if line.strip():
                rec = json.loads(line)
                if self._pattern.search(rec.get("experiment") or ""):
                    self.campaign_spent += rec["cost_usd"]
                    self.campaign_calls += 1
        self._c_offset += end

    @property
    def campaign_stop_at(self) -> float:
        return self.campaign_stop_fraction * self.campaign_cap

    @property
    def campaign_remaining(self) -> float:
        return max(0.0, self.campaign_stop_at - self.campaign_spent)

    def can_afford(self, estimate_usd: float) -> bool:
        ok = super().can_afford(estimate_usd)
        return ok and estimate_usd <= self.batch_fraction * self.campaign_remaining

    def check(self) -> None:
        super().check()
        if self.campaign_spent >= self.campaign_stop_at:
            raise BudgetExceeded(f"campaign spend ${self.campaign_spent:.4f} reached "
                                 f"{self.campaign_stop_fraction:.0%} of the ${self.campaign_cap:.2f} campaign cap")


# ----------------------------------------------------------------- factory

def make_llm(provider: str, model: str | None = None, *, budget: BudgetTracker | None = None, **kwargs) -> LLM:
    """provider: "mock" | "gemini" | "anthropic" | "openai" | "gateway". `model` may be "env:VARNAME" (read from .env)."""
    if model and model.startswith("env:"):
        from agent.secrets import env_setting
        var = model[4:]
        model = env_setting(var)
        if not model:
            raise RuntimeError(f"{var} (model name) is not set in .env")
    if provider == "mock":
        from agent.mock_llm import MockLLM
        return MockLLM(**kwargs)
    if not model:
        raise RuntimeError("a model name is required for a real provider")
    if provider == "gemini":
        from agent.llm_gemini import GeminiLLM
        return GeminiLLM(model, budget=budget, **kwargs)
    if provider == "anthropic":
        from agent.llm_anthropic import AnthropicLLM
        return AnthropicLLM(model, budget=budget, **kwargs)
    if provider == "openai":
        from agent.llm_openai import OpenAILLM
        return OpenAILLM(model, budget=budget, **kwargs)
    if provider == "gateway":
        from agent.llm_gateway import GatewayLLM
        return GatewayLLM(model, budget=budget, **kwargs)
    raise ValueError(f"unknown LLM provider {provider!r}")
