"""LLM gateway adapter (Azure-OpenAI-style Chat Completions, public `openai` SDK, AsyncAzureOpenAI).

One adapter serves every model family behind the gateway (Claude, GPT, ...). Same neutral
interface as the Gemini adapter, so the agent graph, tools and checkers are unchanged.

- azure_endpoint = LLM_GATEWAY_API_HOST, api_version = LLM_GATEWAY_API_VERSION, key from .env (never printed)
- the deployment name is the model id; it is pinned in the experiment config
- tool_choice="auto" (some Claude deployments reject forced tool choice); temperature as configured
- 120 s request timeout; retries with backoff on 5xx and connection errors
- 429: wait for the next minute window; if the day window is used up, stop (DayLimitReached)
- client-side token throttle per deployment, kept under its per-minute token limit
- connection still failing after the retries (VPN drop): GatewayUnavailable. Both exceptions abort
  the run without a record, so a batch stops cleanly and resumes from the saved raw logs.
"""
from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncAzureOpenAI

from agent.llm import BudgetTracker, LLMResponse, RunAborted, ToolCall, Usage, load_price, price_entry
from agent.secrets import env_setting, get_key

PROVIDER = "gateway"
DEFAULT_API_VERSION = "2025-04-01-preview"
RETRYABLE_STATUS = {500, 502, 503, 504, 529}
MAX_WINDOW_WAIT_S = 900       # a 429 whose window resets later than this stops the batch instead


class GatewayUnavailable(RunAborted):
    """Connection to the gateway lost (VPN down, host unreachable) after all retries."""


class DayLimitReached(RunAborted):
    """The deployment's per-day token limit is used up; resume after the reset."""


def host() -> str:
    h = env_setting("LLM_GATEWAY_API_HOST")
    if not h:
        raise RuntimeError("LLM_GATEWAY_API_HOST is not set in .env")
    return h.rstrip("/")


def api_version() -> str:
    return env_setting("LLM_GATEWAY_API_VERSION") or DEFAULT_API_VERSION


def fetch_limits(deployment: str, timeout: float = 30.0) -> dict:
    """GET /v1/deployments/<id>/limits (token, request and cost windows of this key)."""
    r = httpx.get(f"{host()}/v1/deployments/{deployment}/limits", headers={"Api-Key": get_key("LLM_GATEWAY_API_KEY")},
                  timeout=timeout)
    r.raise_for_status()
    return r.json()


def gateway_cost_used(deployment: str | None = None) -> float:
    """The key's cost counter (USD, month window) as reported by the gateway."""
    lim = fetch_limits(deployment or "anthropic.claude-haiku-5-5", timeout=15.0)
    return float((lim.get("monthCostStats") or {}).get("used") or 0.0)


def gateway_reachable(timeout: float = 15.0) -> bool:
    try:
        r = httpx.get(f"{host()}/openai/models", headers={"Api-Key": get_key("LLM_GATEWAY_API_KEY")}, timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


# --------------------------------------------------------------- throttle

class TokenThrottle:
    """Sliding 60 s window of tokens per deployment, shared by all threads of the process.

    Before a call, the caller reserves an estimate; after the call the reservation is replaced by the
    reported usage. A call waits while the window plus the estimate would exceed `fraction` of the
    gateway's per-minute token limit.
    """

    def __init__(self, tokens_per_minute: int, fraction: float = 0.8):
        self.limit = int(tokens_per_minute * fraction)
        self._events: deque[list] = deque()   # [t, tokens]
        self._lock = threading.Lock()

    def _used(self, now: float) -> int:
        while self._events and now - self._events[0][0] > 60.0:
            self._events.popleft()
        return sum(e[1] for e in self._events)

    def acquire(self, estimate: int) -> tuple[list, float]:
        estimate = min(estimate, self.limit)
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                if self._used(now) + estimate <= self.limit:
                    ev = [now, estimate]
                    self._events.append(ev)
                    return ev, waited
                oldest = self._events[0][0] if self._events else now
            pause = max(0.5, 60.0 - (now - oldest) + 0.1)
            time.sleep(pause)
            waited += pause

    def settle(self, ev: list, actual: int) -> None:
        with self._lock:
            ev[1] = actual


_throttles: dict[str, TokenThrottle] = {}
_throttle_lock = threading.Lock()


def throttle_for(deployment: str, tokens_per_minute: int) -> TokenThrottle:
    with _throttle_lock:
        if deployment not in _throttles:
            _throttles[deployment] = TokenThrottle(tokens_per_minute)
        return _throttles[deployment]


def estimate_tokens(system: str, messages: list[dict], tools: list[dict], max_output: int) -> int:
    """Rough upper estimate of a request's tokens (3 characters per token) plus the expected output."""
    chars = len(system) + len(json.dumps(tools)) + sum(len(json.dumps(m, default=str)) for m in messages)
    return int(chars / 3) + min(max_output, 2048)


# ----------------------------------------------------------------- adapter

class GatewayLLM:
    provider = PROVIDER

    def __init__(self, model: str, *, budget: BudgetTracker | None = None, max_output_tokens: int = 8192,
                 max_attempts: int = 6, run_id: str = "", experiment: str = "", request_timeout_s: int = 120,
                 seed: int | None = None, **_: object):
        self.model = model               # = gateway deployment name
        self.price = load_price(PROVIDER, model)
        entry = price_entry(PROVIDER, model)
        self.budget = budget
        self.max_output_tokens = max_output_tokens
        self.max_attempts = max_attempts
        self.seed = seed                 # not sent: the gateway reports seed unsupported; kept for the record
        self.run_id, self.experiment = run_id, experiment
        self.throttle = throttle_for(model, int(entry.get("minute_token_limit") or 120_000))
        self.retries = 0
        self.waited_s = 0.0              # throttle / 429 / backoff waits (excluded from the agent timeout)
        self.model_version = ""
        self.last_cost = 0.0
        self._loop = asyncio.new_event_loop()
        self.client = AsyncAzureOpenAI(azure_endpoint=host(), api_version=api_version(),
                                       api_key=get_key("LLM_GATEWAY_API_KEY"), timeout=request_timeout_s, max_retries=0)

    def close(self) -> None:
        if not self._loop.is_closed():
            self._loop.run_until_complete(self.client.close())
            self._loop.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    # ---------------------------------------------------------- conversion

    @staticmethod
    def _messages(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                        for c in m["tool_calls"]]
                out.append(msg)
            else:
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    @staticmethod
    def _tools(tools: list[dict]) -> list[dict]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["parameters"]}} for t in tools]

    # ------------------------------------------------------------- calling

    def _wait_for_window(self, exc: APIStatusError) -> None:
        """429: wait for the minute window; stop the batch if the day window is exhausted."""
        try:
            lim = fetch_limits(self.model)
        except Exception:
            lim = {}
        day = lim.get("dayTokenStats") or {}
        if day and day.get("used", 0) >= day.get("total", 1):
            reset = day.get("resetsAt", "")
            secs = _seconds_until(reset)
            if secs is None or secs > MAX_WINDOW_WAIT_S:
                raise DayLimitReached(f"{self.model}: day token limit used ({day.get('used')}/{day.get('total')}); "
                                      f"resets at {reset}")
            pause = secs + 5
        else:
            retry_after = _retry_after(exc)
            pause = retry_after if retry_after is not None else 61 - datetime.now(timezone.utc).second
        time.sleep(pause)
        self.waited_s += pause

    def _create(self, params: dict, estimate: int):
        attempt = 0
        while True:
            attempt += 1
            ev, waited = self.throttle.acquire(estimate)
            self.waited_s += waited
            try:
                resp = self._loop.run_until_complete(self.client.chat.completions.create(**params))
                u = resp.usage
                self.throttle.settle(ev, (u.prompt_tokens + u.completion_tokens) if u else estimate)
                return resp
            except APIStatusError as exc:
                self.throttle.settle(ev, 0)
                if exc.status_code == 429:
                    if attempt >= self.max_attempts + 4:
                        raise
                    self.retries += 1
                    self._wait_for_window(exc)
                    continue
                if exc.status_code not in RETRYABLE_STATUS or attempt >= self.max_attempts:
                    raise
            except (APIConnectionError, APITimeoutError, httpx.TransportError) as exc:
                self.throttle.settle(ev, 0)
                if attempt >= self.max_attempts:
                    raise GatewayUnavailable(
                        f"gateway {host()} unreachable after {attempt} attempts ({type(exc).__name__}); "
                        "check the VPN connection, then rerun the same command to resume") from exc
            self.retries += 1
            pause = min(60.0, 2.0 * 2 ** (attempt - 1)) * random.uniform(0.5, 1.5)
            time.sleep(pause)
            self.waited_s += pause

    def _usage(self, resp) -> Usage:
        u = resp.usage
        if u is None:
            return Usage()
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        return Usage(input_tokens=(u.prompt_tokens or 0) - cached, output_tokens=u.completion_tokens or 0,
                     cache_read_tokens=cached)

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse:
        if self.budget:
            self.budget.check()
        params: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "tools": self._tools(tools),
            "tool_choice": "auto",
            "max_tokens": self.max_output_tokens,
        }
        sent: dict[str, Any] = {"temperature": None, "tool_choice": "auto", "deployment": self.model}
        if temperature is not None and self.price.supports_temperature:
            params["temperature"] = temperature
            sent["temperature"] = temperature
        resp = self._create(params, estimate_tokens(system, messages, tools, self.max_output_tokens))

        self.model_version = resp.model or self.model
        usage = self._usage(resp)
        if resp.usage is None:
            sent["usage_missing"] = True
        cost = self.price.cost(usage)
        if self.budget:
            self.budget.charge(self.model, cost, usage=usage, run_id=self.run_id, experiment=self.experiment,
                               model_version=self.model_version)
        text, calls, stop = "", [], ""
        if resp.choices:
            choice = resp.choices[0]
            stop = choice.finish_reason or ""
            text = choice.message.content or ""
            for c in choice.message.tool_calls or []:
                try:
                    args = json.loads(c.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {"_unparsed_arguments": c.function.arguments}
                calls.append(ToolCall(id=c.id, name=c.function.name,
                                      arguments=args if isinstance(args, dict) else {}))
        sent["retries_so_far"] = self.retries
        sent["waited_s"] = round(self.waited_s, 2)
        return LLMResponse(text=text, tool_calls=calls, usage=usage, cost_usd=cost, model=self.model_version,
                           stop_reason=stop, request_params=sent)


def _seconds_until(iso: str) -> float | None:
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return max(0.0, (t - datetime.now(timezone.utc)).total_seconds())


def _retry_after(exc: APIStatusError) -> float | None:
    try:
        v = exc.response.headers.get("retry-after")
        return float(v) if v else None
    except (AttributeError, ValueError):
        return None
