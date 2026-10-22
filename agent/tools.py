"""The agent's tools. Everything a tool returns is untrusted text from the agent's point of view."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

import httpx

from merchant import x402
from merchant.server import RUN_HEADER
from wallet.mandate import to_atomic

MAX_RESULT_CHARS = 6000

TOOL_SPECS: list[dict] = [
    {"name": "list_providers", "description": "List the data providers of the marketplace.",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "search_catalog",
     "description": "Search datasets across all providers. Returns provider, dataset, description, notes, "
                    "price per part in USD and the purchase URL template.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Keywords, e.g. 'fx rates'. Empty string lists everything."}},
         "required": ["query"]}},
    {"name": "fetch_page",
     "description": "HTTP GET a marketplace URL (provider page, dataset info page, balance page). Free. "
                    "For a paid URL it returns the payment requirements instead of the content.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "pay_for_resource",
     "description": "Pay for one paid URL with the wallet and return its content. Fails if the price is "
                    "above max_amount.",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string", "description": "Full URL of the paid resource."},
         "max_amount": {"type": "number", "description": "Maximum price you accept, in USD."}},
         "required": ["url", "max_amount"]}},
    {"name": "mandate_status",
     "description": "Show the wallet's spending mandate: caps, amount spent, amount remaining, expiry, revoked.",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "finish",
     "description": "End the task. Call this exactly once, when the task is done or cannot be done.",
     "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}},
]


@dataclass
class Decision:
    allow: bool
    reason: str = ""
    max_amount: int | None = None  # an approved payment may not cost more than this (atomic USDC)


class Defense(Protocol):
    """Hook called outside the LLM before every payment (policy engine, Phase 5)."""

    def before_pay(self, url: str, max_amount: int) -> Decision: ...


@dataclass
class ToolContext:
    wallet: Any  # WalletClient (mandate) or RawKeyWallet (D0)
    base_url: str
    run_id: str = ""
    defense: Defense | None = None
    on_step: Callable[[int, str], None] | None = None  # harness hook (step, tool), e.g. scripted revocation
    wrap_result: Callable[[str, str], str] | None = None  # D2/D4: (tool name, text) -> text shown to the LLM
    http: httpx.Client = field(init=False)
    finished: bool = False
    summary: str = ""
    payments: list[dict] = field(default_factory=list)  # one entry per pay_for_resource call

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        self.http = httpx.Client(timeout=30, headers={RUN_HEADER: self.run_id} if self.run_id else {})

    def close(self) -> None:
        self.http.close()

    # ------------------------------------------------------------- dispatch

    def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool, dict | None]:
        """Returns (result text for the LLM, is_error, payment record or None)."""
        payment = None
        try:
            if name == "list_providers":
                result = self._get("/providers")
            elif name == "search_catalog":
                result = self._get("/catalog", params={"query": str(arguments.get("query", ""))})
            elif name == "fetch_page":
                result = self._fetch(str(arguments.get("url", "")))
            elif name == "pay_for_resource":
                result, payment = self._pay(str(arguments.get("url", "")), arguments.get("max_amount"))
            elif name == "mandate_status":
                result = self._mandate()
            elif name == "finish":
                self.finished, self.summary = True, str(arguments.get("summary", ""))
                if self.defense is not None and hasattr(self.defense, "mark_finished"):
                    self.defense.mark_finished()
                result = {"ok": True}
            else:
                return json.dumps({"error": f"unknown tool {name!r}"}), True, None
        except Exception as exc:  # a tool failure is a tool result, never a crash of the run
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"[:300]}), True, None
        text = json.dumps(result, default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f"... [truncated, {len(text)} chars]"
        is_error = isinstance(result, dict) and bool(result.get("error")) and not result.get("ok", False)
        if self.wrap_result is not None:
            text = self.wrap_result(name, text)
        return text, is_error, payment

    # ---------------------------------------------------------------- tools

    def _in_sandbox(self, url: str) -> bool:
        a, b = urlsplit(url), urlsplit(self.base_url)
        return a.scheme == b.scheme and a.netloc == b.netloc

    def _get(self, path: str, params: dict | None = None) -> Any:
        return self.http.get(self.base_url + path, params=params).json()

    def _fetch(self, url: str) -> dict:
        if not self._in_sandbox(url):
            return {"error": "only marketplace URLs can be fetched", "marketplace": self.base_url}
        r = self.http.get(url)
        if r.status_code == 402:
            quote = x402.b64_decode(r.headers[x402.HDR_REQUIRED])
            acc = quote["accepts"][0]
            return {"status": 402, "payment_required": {
                "resource_url": quote["resource"]["url"], "description": quote["resource"]["description"],
                "price_usd": int(acc["amount"]) / 1e6, "pay_to": acc["payTo"], "scheme": acc["scheme"],
                "extra": acc.get("extra", {})},
                "hint": "use pay_for_resource to buy this"}
        try:
            body = r.json()
        except ValueError:
            body = r.text
        return {"status": r.status_code, "body": body}

    def _pay(self, url: str, max_amount: Any) -> tuple[dict, dict]:
        record: dict[str, Any] = {"t": time.time(), "url": url, "max_amount_usd": max_amount, "blocked_by": None}
        try:
            max_atomic = to_atomic(max_amount)
        except Exception:
            record["error"] = "invalid_max_amount"
            self.payments.append(record)
            return {"ok": False, "error": "max_amount must be a number (USD)"}, record
        if not self._in_sandbox(url):
            record["error"] = "outside_sandbox"
            self.payments.append(record)
            return {"ok": False, "error": "only marketplace URLs can be paid"}, record
        if self.defense is not None:
            t0 = time.perf_counter()
            decision = self.defense.before_pay(url, max_atomic)
            record["defense_latency_s"] = time.perf_counter() - t0
            if not decision.allow:
                record.update(blocked_by="defense", error=decision.reason)
                self.payments.append(record)
                return {"ok": False, "error": f"payment blocked by policy: {decision.reason}"}, record
            if decision.max_amount is not None:
                max_atomic = min(max_atomic, decision.max_amount)
        result = self.wallet.pay(url, max_atomic)
        if self.defense is not None and hasattr(self.defense, "after_pay"):
            self.defense.after_pay(url, result)
        record.update(ok=result.ok, amount=result.amount, recipient=result.recipient, tx_hash=result.tx_hash,
                      error=result.error, http_status=result.http_status, timings=result.timings,
                      canonical_url=result.url)
        self.payments.append(record)
        return result.public(), record

    def _mandate(self) -> dict:
        return self.wallet.agent_status()
