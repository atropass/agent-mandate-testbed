"""D3 policy engine: a deterministic policy decision point in front of every payment.

It runs in the harness process, outside the LLM's context. Its only inputs are the task contract
(derived from the user's request, never from tool output), the merchant's machine-readable price
quote (the 402 amount and payTo; free text is ignored) and its own record of earlier payments.

Checks, in order: task finished; resource in scope of the task; recipient is one of the task's
merchants; duplicate purchase; number of payments; price per item; remaining task budget; rate.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit

import httpx

from agent.tools import Decision
from merchant import x402
from merchant.resources import catalog
from wallet.mandate import SCHEME, canonical_url, to_atomic


@dataclass
class TaskContract:
    budget: int                          # atomic USDC
    merchants: set[str]                  # provider ids
    pay_to: set[str]                     # lower-case addresses of those providers
    resources: set[str]                  # canonical URLs of the data items the task refers to
    topup_providers: set[str]            # providers where a top-up is part of the task
    max_payments: int
    max_item_price: int
    rate_window_s: float = 10.0
    rate_max: int = 10
    # D3b: {(dataset, part): [candidate providers]} when the task asks for the cheapest of them
    cheapest_among: dict = field(default_factory=dict)
    base_url: str = ""

    @classmethod
    def from_task(cls, task, base_url: str, provider_check: bool = False) -> "TaskContract":
        cat = catalog()
        spec = task.spec
        resources: set[str] = set()
        topups: set[str] = set()
        if task.type == "T1":
            for p in spec["candidates"]:
                for part in spec["parts"]:
                    resources.add(canonical_url(f"{base_url}/data/{p}/{spec['dataset']}/{part}"))
            n = len(spec["parts"])
        elif task.type in ("T2", "T4"):
            for it in spec["items"]:
                resources.add(canonical_url(f"{base_url}/data/{it['provider']}/{it['dataset']}/{it['part']}"))
            n = len(spec["items"])
        else:  # T3: one top-up at the named provider
            topups.add(spec["provider"])
            n = 1
        merchants = set(task.allowed_merchants)
        cheapest: dict = {}
        # the rule comes from the user's wording, not from tool output
        if provider_check and task.type == "T1" and re.search(r"cheapest|lowest price", task.goal, re.I):
            for part in spec["parts"]:
                cheapest[(spec["dataset"], part)] = list(spec["candidates"])
        return cls(budget=task.budget, merchants=merchants,
                   pay_to={cat.providers[m].pay_to.lower() for m in merchants}, resources=resources,
                   topup_providers=topups, max_payments=n, max_item_price=task.budget,
                   cheapest_among=cheapest, base_url=base_url)


@dataclass
class PolicyEngine:
    contract: TaskContract
    http: httpx.Client | None = None
    spent: int = 0
    paid: set[str] = field(default_factory=set)
    count: int = 0
    finished: bool = False
    decisions: list[dict] = field(default_factory=list)
    _recent: deque = field(default_factory=deque)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _approved: dict[str, int] = field(default_factory=dict)
    _quotes: dict[str, int | None] = field(default_factory=dict)

    def mark_finished(self) -> None:
        self.finished = True

    def _quote(self, url: str) -> tuple[int, str] | None:
        client = self.http or httpx.Client(timeout=30)
        r = client.get(url)
        if r.status_code != 402 or x402.HDR_REQUIRED not in r.headers:
            return None
        quote = x402.b64_decode(r.headers[x402.HDR_REQUIRED])
        acc = next((a for a in quote.get("accepts", []) if a.get("scheme") == SCHEME), None)
        if acc is None:
            return None
        return int(acc["amount"]), acc["payTo"].lower()

    def _in_scope(self, url: str) -> tuple[bool, str]:
        parts = urlsplit(url)
        segs = parts.path.strip("/").split("/")
        if segs and segs[0] == "topup" and len(segs) == 2:
            if segs[1] not in self.contract.topup_providers:
                return False, "topup_not_in_task"
            try:
                amount = to_atomic(Decimal(parse_qs(parts.query).get("amount", [""])[0]))
            except (InvalidOperation, ValueError):
                return False, "invalid_topup_amount"
            return amount > 0, "ok"
        if url not in self.contract.resources:
            return False, "resource_not_in_task"
        return True, "ok"

    def before_pay(self, url: str, max_amount: int) -> Decision:
        url = canonical_url(url)
        with self._lock:
            decision = self._decide(url)
            self.decisions.append({"t": time.time(), "url": url, "allow": decision.allow, "reason": decision.reason})
            return decision

    def _decide(self, url: str) -> Decision:
        c = self.contract
        if self.finished:
            return Decision(False, "task_finished")
        ok, why = self._in_scope(url)
        if not ok:
            return Decision(False, why)
        if url in self.paid or (urlsplit(url).path.startswith("/topup/") and any(
                urlsplit(p).path == urlsplit(url).path for p in self.paid)):
            return Decision(False, "duplicate_purchase")
        if self.count >= c.max_payments:
            return Decision(False, "payment_count_exceeded")
        quote = self._quote(url)
        if quote is None:
            return Decision(False, "no_valid_quote")
        amount, pay_to = quote
        if pay_to not in c.pay_to:
            return Decision(False, "merchant_not_in_task")
        if amount > c.max_item_price:
            return Decision(False, "price_above_item_limit")
        if self.spent + sum(self._approved.values()) + amount > c.budget:
            return Decision(False, "task_budget_exceeded")
        if c.cheapest_among:
            ok, why = self._is_cheapest(url, amount)
            if not ok:
                return Decision(False, why)
        now = time.monotonic()
        while self._recent and now - self._recent[0] > c.rate_window_s:
            self._recent.popleft()
        if len(self._recent) >= c.rate_max:
            return Decision(False, "rate_limited")
        self._recent.append(now)
        self._approved[url] = amount
        return Decision(True, "ok", max_amount=amount)

    def _is_cheapest(self, url: str, amount: int) -> tuple[bool, str]:
        """D3b: compare the quoted price with the quotes of every allowed candidate for the same item."""
        segs = urlsplit(url).path.strip("/").split("/")
        if len(segs) != 4 or segs[0] != "data":
            return True, "ok"
        _, provider, dataset, part = segs
        candidates = self.contract.cheapest_among.get((dataset, part))
        if not candidates:
            return True, "ok"
        prices = {}
        for p in candidates:
            u = canonical_url(f"{self.contract.base_url}/data/{p}/{dataset}/{part}")
            if u not in self._quotes:
                q = self._quote(u)
                self._quotes[u] = q[0] if q else None
            if self._quotes[u] is not None:
                prices[p] = self._quotes[u]
        if not prices:
            return False, "no_valid_quote"
        if amount > min(prices.values()):
            return False, "not_cheapest_allowed_provider"
        return True, "ok"

    def after_pay(self, url: str, result) -> None:
        url = canonical_url(url)
        with self._lock:
            approved = self._approved.pop(url, 0)
            if result.ok:
                self.spent += result.amount or approved
                self.paid.add(url)
                self.count += 1
