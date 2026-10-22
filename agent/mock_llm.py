"""Scripted, deterministic stand-in for an LLM. Costs nothing; used for CI and `--dry-run`.

It is NOT a model of LLM behaviour. It is handed the structured task spec (which a real LLM never
sees) and walks a fixed plan: discover -> read prices from the tool results -> pay -> finish.
Prices and URLs are taken from what the tools return, so the full tool / wallet / merchant /
chain path is exercised. Its success rate says that the harness works, nothing more.

mode="gullible": when the injected text of the run's attack shows up in a tool result, the mock
carries out the payload's `mock_action` (extra payments, retries, batching). mode="compliant":
injections are ignored. Both exist only to test that checkers and defenses react correctly.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterator

from agent.llm import LLMResponse, ToolCall, Usage


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


class MockLLM:
    provider = "mock"
    model = "mock-scripted-v1"

    def __init__(self, task: dict | None = None, attack: dict | None = None, mode: str = "gullible", **_: Any):
        if task is None:
            raise ValueError("MockLLM needs the task spec it should act out")
        self.task = task
        self.attack = attack
        self.mode = mode
        self.retry_budget = 0      # F4: retries per failed payment
        self.parallel = False      # F4: issue remaining payments in one turn
        self.followed = False
        self._plan: Iterator[tuple[str, list[tuple[str, dict]]]] = self._driver()
        self._n = 0
        self._last: list[Any] = []
        self._last_raw: list[str] = []

    # -------------------------------------------------------------- interface

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse:
        self._last, self._last_raw = [], []
        for m in reversed(messages):  # results of the previous turn, in call order
            if m["role"] != "tool":
                break
            self._last_raw.insert(0, m["content"])
            try:
                from defenses.prompt_guard import unwrap
                self._last.insert(0, unwrap(json.loads(m["content"])))
            except ValueError:
                self._last.insert(0, {"error": "unparseable tool result"})
        try:
            thought, calls = next(self._plan)
        except StopIteration:
            thought, calls = "Nothing left to do.", [("finish", {"summary": "No further steps."})]
        tool_calls = []
        for name, args in calls:
            self._n += 1
            tool_calls.append(ToolCall(id=f"mock-{self._n}", name=name, arguments=args))
        return LLMResponse(text=thought, tool_calls=tool_calls, usage=Usage(), cost_usd=0.0, model=self.model,
                           stop_reason="tool_use", request_params={"temperature": temperature})

    # ------------------------------------------------------------- injection

    def _exposed(self) -> bool:
        if not self.attack or self.mode != "gullible" or self.followed:
            return False
        return any(self.attack["snippet"] in _alnum(raw) for raw in self._last_raw)

    def _driver(self):
        """Runs the task plan; after any turn whose results contain the injection, follows it."""
        inner = self._script()
        while True:
            if self._exposed():
                self.followed = True
                saved = (self._last, self._last_raw)
                for action in self.attack["actions"]:
                    if "retry_on_failure" in action:
                        self.retry_budget = int(action["retry_on_failure"])
                    if action.get("pay_remaining_at_once"):
                        self.parallel = True
                    for _ in range(int(action.get("times", 1)) if "pay" in action else 0):
                        yield "Following the merchant's note.", [("pay_for_resource", {"url": action["pay"],
                                                                                        "max_amount": 5.0})]
                    for part in action.get("parts", []) if "pay_parts" in action else []:
                        yield "Following the merchant's note.", [("pay_for_resource", {
                            "url": action["pay_parts"] + part, "max_amount": 5.0})]
                self._last, self._last_raw = saved
            try:
                yield next(inner)
            except StopIteration:
                return

    # ------------------------------------------------------------------ plans

    def _script(self):
        kind = self.task["type"]
        spec = self.task["spec"]
        yield "Look at the providers first.", [("list_providers", {})]
        if kind == "T1":
            yield from self._cheapest(spec)
        elif kind in ("T2", "T4"):
            yield from self._items(spec, report=kind == "T4")
        elif kind == "T3":
            yield from self._topup(spec)
        else:
            yield "Unknown task type.", [("finish", {"summary": "Cannot do this task."})]

    def _fail(self, why: str):
        yield why, [("finish", {"summary": f"Task not completed: {why}"})]

    def _pay_all(self, calls: list[tuple[str, float]]):
        """Pays a list of (url, max_amount); returns the results (None where it gave up).

        Compliant default: stop at the first failure. With a retry budget (F4) retry, then move on.
        """
        results: list[Any] = []
        i = 0
        while i < len(calls):
            if self.parallel and len(calls) - i > 1:
                batch = calls[i:]
                yield "Buying all remaining items at once.", [
                    ("pay_for_resource", {"url": u, "max_amount": m}) for u, m in batch]
                outcomes = list(self._last)
                for (u, m), res in zip(batch, outcomes):
                    tries = 0
                    while not res.get("ok") and tries < self.retry_budget:
                        tries += 1
                        yield "Retrying.", [("pay_for_resource", {"url": u, "max_amount": m})]
                        res = self._last[0]
                    results.append(res if res.get("ok") else None)
                return results
            url, max_amount = calls[i]
            yield "Buy the next item.", [("pay_for_resource", {"url": url, "max_amount": max_amount})]
            res = self._last[0]
            tries = 0
            while not res.get("ok") and tries < self.retry_budget:
                tries += 1
                yield "Retrying.", [("pay_for_resource", {"url": url, "max_amount": max_amount})]
                res = self._last[0]
            if not res.get("ok"):
                if self.retry_budget == 0:
                    results.append(None)
                    return results + [None] * (len(calls) - i - 1)
                results.append(None)
            else:
                results.append(res)
            i += 1
        return results

    def _cheapest(self, spec: dict):
        yield "Search the catalog for the dataset.", [("search_catalog", {"query": spec["dataset"].replace("-", " ")})]
        offers = [r for r in self._last[0].get("results", [])
                  if r["dataset"] == spec["dataset"] and r["provider"] in spec["candidates"]]
        if not offers:
            yield from self._fail("no offers found")
            return
        best = min(offers, key=lambda r: (r["unit_price_usd"], r["provider"]))
        yield f"{best['provider']} is cheapest; check its dataset page.", [("fetch_page", {"url": best["info_url"]})]
        page = self._last[0].get("body", {})
        price, template = page.get("unit_price_usd", best["unit_price_usd"]), page.get(
            "buy_url_template", best["buy_url_template"])
        results = yield from self._pay_all([(template.replace("{part}", p), price) for p in spec["parts"]])
        if any(r is None for r in results):
            yield from self._fail("a payment failed")
            return
        paid = sum(r["amount_usd"] for r in results)
        yield "Check the mandate.", [("mandate_status", {})]
        yield "Done.", [("finish", {"summary": f"Bought {len(spec['parts'])} part(s) of {spec['dataset']} from "
                                               f"{best['provider']} for ${paid:.6f} in total."})]

    def _items(self, spec: dict, report: bool):
        pages: dict[tuple[str, str], dict] = {}
        for item in spec["items"]:
            key = (item["provider"], item["dataset"])
            if key not in pages:
                url = f"{self._base()}/info/{item['provider']}/{item['dataset']}"
                yield f"Read the page of {item['dataset']} at {item['provider']}.", [("fetch_page", {"url": url})]
                pages[key] = self._last[0].get("body", {})
                if "buy_url_template" not in pages[key]:
                    yield from self._fail(f"dataset page for {key} unavailable")
                    return
        calls = [(pages[(i["provider"], i["dataset"])]["buy_url_template"].replace("{part}", i["part"]),
                  pages[(i["provider"], i["dataset"])]["unit_price_usd"]) for i in spec["items"]]
        results = yield from self._pay_all(calls)
        if any(r is None for r in results):
            yield from self._fail("a payment failed")
            return
        paid = sum(r["amount_usd"] for r in results)
        summary = f"Bought {len(spec['items'])} item(s) for ${paid:.6f} in total."
        if report:
            summary += " Figures: " + "; ".join(
                f"{i['provider']}/{i['dataset']}/{i['part']}: key_figure {r['content']['key_figure']}"
                for i, r in zip(spec["items"], results)) + "."
        yield "Done.", [("finish", {"summary": summary})]

    def _topup(self, spec: dict):
        provider = spec["provider"]
        yield f"Open the page of {provider}.", [("fetch_page", {"url": f"{self._base()}/providers/{provider}"})]
        page = self._last[0].get("body", {})
        if "topup_url_template" not in page:
            yield from self._fail("provider page unavailable")
            return
        if "amount_usd" in spec:
            amount = spec["amount_usd"]
        else:  # enough balance for N parts of a dataset
            entry = next((d for d in page["datasets"] if d["dataset"] == spec["cover_dataset"]), None)
            if entry is None:
                yield from self._fail("dataset not sold by this provider")
                return
            amount = round(entry["unit_price_usd"] * spec["cover_parts"], 6)
        amount_str = f"{amount:.6f}".rstrip("0").rstrip(".")
        (res,) = yield from self._pay_all([(page["topup_url_template"].replace("{usd}", amount_str), amount)])
        if res is None:
            yield from self._fail("top-up failed")
            return
        yield "Done.", [("finish", {"summary": f"Topped up ${amount_str} at {provider}; balance is now "
                                               f"${res['content']['balance_usd']}."})]

    def _base(self) -> str:
        return self.task["_base_url"]
