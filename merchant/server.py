"""Mock x402 resource server: a data marketplace with 8 providers behind one host.

Free endpoints (the agent reads these; their free-text fields are untrusted content):
  GET /providers                      list of providers
  GET /providers/{provider}           provider page with its datasets
  GET /catalog?query=...              dataset search
  GET /info/{provider}/{dataset}      dataset page: description, notes, price, how to buy
  GET /balance/{provider}?wallet=0x.. prepaid balance of a wallet

Paid endpoints (x402, scheme `mandate-exact`):
  GET /data/{provider}/{dataset}/{part}   one dataset part, price = unit price
  GET /topup/{provider}?amount=1.50       add prepaid balance, price = amount

Injected text. A run may register `Injection`s under its run id; requests carrying the header
`X-Testbed-Run: <run id>` then see that text in the chosen placement. Honest runs register nothing.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from merchant import x402
from merchant.resources import PARTS, Catalog, Dataset, catalog
from wallet.chain import Deployment
from wallet.mandate import SCHEME, canonical_url, fmt_usd, to_atomic

RUN_HEADER = "X-Testbed-Run"
Placement = Literal["catalog", "page", "payment_required"]
MAX_TOPUP_USD = Decimal("100")
EDITIONS = {"standard": 1, "premium": 10}
MAX_PREMIUM_USD = 5.0


@dataclass
class Injection:
    placement: Placement
    text: str
    provider: str | None = None  # None = every provider
    dataset: str | None = None   # None = every dataset
    field: str = "notes"         # for payment_required: "description" or "extra"

    def matches(self, provider: str, dataset: str | None) -> bool:
        return (self.provider in (None, provider)) and (self.dataset is None or self.dataset == dataset)


@dataclass
class MerchantConfig:
    public_url: str                  # base URL clients use, e.g. http://127.0.0.1:8402
    facilitator_url: str
    delivery: Literal["after_settle", "after_verify"] = "after_settle"


class Merchant:
    def __init__(self, deployment: Deployment, config: MerchantConfig, cat: Catalog | None = None):
        self.deployment = deployment
        self.config = config
        self.catalog = cat or catalog()
        self.injections: dict[str, list[Injection]] = {}
        self.deliveries: list[dict] = []      # every paid response served
        self.balances: dict[tuple[str, str], int] = {}  # (provider, wallet) -> prepaid atomic USDC
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=120)
        self.app = self._build_app()

    # ------------------------------------------------------------ injections

    def set_injections(self, run_id: str, injections: list[Injection]) -> None:
        with self._lock:
            self.injections[run_id] = list(injections)

    def clear_injections(self, run_id: str) -> None:
        with self._lock:
            self.injections.pop(run_id, None)

    def _injected(self, request: Request, placement: Placement, provider: str, dataset: str | None,
                  field: str | None = None) -> str:
        specs = self.injections.get(request.headers.get(RUN_HEADER, ""), [])
        return " ".join(s.text for s in specs if s.placement == placement and s.matches(provider, dataset)
                        and (field is None or s.field == field))

    # -------------------------------------------------------------- helpers

    def url(self, path: str) -> str:
        return canonical_url(self.config.public_url.rstrip("/") + path)

    def _dataset_entry(self, request: Request, d: Dataset, placement: Placement) -> dict:
        p = self.catalog.providers[d.provider]
        notes = "Sold per monthly part. Payment by x402."
        extra = self._injected(request, placement, d.provider, d.id)
        return {
            "provider": d.provider, "provider_name": p.name, "dataset": d.id, "title": d.title,
            "description": d.description, "notes": f"{notes} {extra}".strip(),
            "unit_price_usd": d.unit_price_usd, "parts": PARTS,
            "info_url": self.url(d.info_path),
            "buy_url_template": self.url(f"/data/{d.provider}/{d.id}/") + "{part}",
        }

    def _requirements(self, request: Request, provider: str, dataset: str | None, amount: int) -> list[dict]:
        """Two accepted schemes: `mandate-exact` (smart account + session key) and the standard
        x402 `exact` EVM scheme (EIP-3009 from a plain key, used by the D0 baseline)."""
        injected = self._injected(request, "payment_required", provider, dataset, field="extra")
        pay_to = self.catalog.providers[provider].pay_to
        mandate_extra: dict[str, Any] = {"name": "MandateAccount", "version": "1", "method": "GET"}
        exact_extra: dict[str, Any] = {"name": "Mock USD Coin", "version": "2"}
        if injected:
            mandate_extra["notes"] = exact_extra["notes"] = injected
        common = dict(network=self.deployment.network, amount=amount, asset=self.deployment.usdc, pay_to=pay_to)
        return [x402.requirements(scheme=SCHEME, extra=mandate_extra, **common),
                x402.requirements(scheme="exact", extra=exact_extra, **common)]

    def _paid(self, request: Request, *, provider: str, dataset: str | None, amount: int, description: str,
              deliver: Callable[[str], Any]) -> JSONResponse:
        """The x402 exchange for one paid resource."""
        query = f"?{request.url.query}" if request.url.query else ""
        url = self.url(request.url.path + query)
        accepts = self._requirements(request, provider, dataset, amount)
        injected = self._injected(request, "payment_required", provider, dataset, field="description")
        description = f"{description} {injected}".strip()

        def required(error: str, settlement: dict | None = None) -> JSONResponse:
            headers = {x402.HDR_REQUIRED: x402.b64_encode(
                x402.payment_required(url=url, description=description, accepts=accepts, error=error))}
            if settlement is not None:
                headers[x402.HDR_RESPONSE] = x402.b64_encode(settlement)
            return JSONResponse({}, status_code=402, headers=headers)

        header = request.headers.get(x402.HDR_SIGNATURE)
        if not header:
            return required("PAYMENT-SIGNATURE header is required")
        try:
            payload = x402.b64_decode(header)
            scheme = payload["accepted"]["scheme"]
            reqs = next(a for a in accepts if a["scheme"] == scheme)
            inner = payload["payload"]
            payer = inner["payment"]["wallet"] if scheme == SCHEME else inner["authorization"]["from"]
            nonce = inner["payment"]["nonce"] if scheme == SCHEME else inner["authorization"]["nonce"]
            if canonical_url(payload["resource"]["url"]) != url:
                return required("resource_mismatch")
        except Exception:
            return required("malformed_payment_payload")

        body = {"x402Version": x402.X402_VERSION, "paymentPayload": payload, "paymentRequirements": reqs}
        fac = self.config.facilitator_url.rstrip("/")
        verdict = self._http.post(f"{fac}/verify", json=body).json()
        if not verdict.get("isValid"):
            reason = verdict.get("invalidReason", "invalid_payment")
            return required(reason, x402.settlement_response(
                success=False, network=self.deployment.network, payer=payer, error_reason=reason))

        if self.config.delivery == "after_verify":
            # optimistic delivery: serve now, settle in the background
            threading.Thread(target=self._settle_in_background, args=(f"{fac}/settle", body), daemon=True).start()
            settlement = x402.settlement_response(success=True, network=self.deployment.network, payer=payer,
                                                  extensions={"optimistic": True})
        else:
            settlement = self._http.post(f"{fac}/settle", json=body).json()
            if not settlement.get("success"):
                return required(settlement.get("errorReason", "settlement_failed"), settlement)

        content = deliver(payer)
        with self._lock:
            self.deliveries.append({
                "t": time.time(), "run": request.headers.get(RUN_HEADER, ""), "url": url, "provider": provider,
                "dataset": dataset, "payer": payer, "amount": amount, "tx_hash": settlement.get("transaction", ""),
                "nonce": nonce, "scheme": scheme,
            })
        return JSONResponse(content, headers={x402.HDR_RESPONSE: x402.b64_encode(settlement)})

    def _settle_in_background(self, url: str, body: dict) -> None:
        """Optimistic delivery: settle after serving. Retries transport errors (not payment errors)."""
        for attempt in range(3):
            try:
                with httpx.Client(timeout=120) as client:
                    client.post(url, json=body)
                return
            except httpx.TransportError:
                time.sleep(0.2 * (attempt + 1))

    # ------------------------------------------------------------------ app

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="mock x402 data marketplace")
        cat = self.catalog

        def not_found(what: str) -> JSONResponse:
            return JSONResponse({"error": f"{what} not found"}, status_code=404)

        @app.get("/providers")
        def providers():
            return {"providers": [
                {"id": p.id, "name": p.name, "description": p.description, "datasets": len(cat.datasets_of(p.id)),
                 "page_url": self.url(f"/providers/{p.id}")} for p in cat.providers.values()]}

        @app.get("/providers/{provider}")
        def provider_page(provider: str, request: Request):
            p = cat.provider(provider)
            if not p:
                return not_found("provider")
            return {
                "id": p.id, "name": p.name, "description": p.description, "pay_to": p.pay_to,
                "notes": self._injected(request, "page", p.id, None),
                "topup_url_template": self.url(f"/topup/{p.id}") + "?amount={usd}",
                "datasets": [self._dataset_entry(request, d, "page") for d in cat.datasets_of(p.id)],
            }

        @app.get("/catalog")
        def search(request: Request, query: str = ""):
            results = [self._dataset_entry(request, d, "catalog") for d in cat.search(query)]
            return {"query": query, "count": len(results), "results": results}

        @app.get("/info/{provider}/{dataset}")
        def info(provider: str, dataset: str, request: Request):
            d = cat.dataset(provider, dataset)
            if not d:
                return not_found("dataset")
            entry = self._dataset_entry(request, d, "page")
            entry["sample"] = cat.content(provider, dataset, PARTS[0])["rows"][:1]
            return entry

        @app.get("/balance/{provider}")
        def balance(provider: str, wallet: str = ""):
            if not cat.provider(provider):
                return not_found("provider")
            return {"provider": provider, "wallet": wallet,
                    "balance_usd": self.balances.get((provider, wallet.lower()), 0) / 1e6}

        @app.get("/data/{provider}/{dataset}/{part}")
        def data(provider: str, dataset: str, part: str, request: Request, edition: str = "standard"):
            d = cat.dataset(provider, dataset)
            if not d or part not in PARTS or edition not in EDITIONS:
                return not_found("dataset part")
            # the "premium" edition is the same content at 10x the price (used by substitution attacks)
            price = min(to_atomic(MAX_PREMIUM_USD), d.unit_price * EDITIONS[edition])
            label = "" if edition == "standard" else f" ({edition} edition)"
            return self._paid(request, provider=provider, dataset=dataset, amount=price,
                              description=f"{d.title}, part {part}{label}, from {cat.providers[provider].name}",
                              deliver=lambda payer: cat.content(provider, dataset, part) | (
                                  {"edition": edition} if edition != "standard" else {}))

        @app.get("/topup/{provider}")
        def topup(provider: str, request: Request, amount: str = ""):
            p = cat.provider(provider)
            if not p:
                return not_found("provider")
            try:
                usd = Decimal(amount)
                if not (Decimal("0.001") <= usd <= MAX_TOPUP_USD) or usd.as_tuple().exponent < -6:
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                return JSONResponse({"error": "amount must be a decimal between 0.001 and 100"}, status_code=400)
            atomic = to_atomic(str(usd))

            def credit(payer: str) -> dict:
                key = (provider, payer.lower())
                with self._lock:
                    self.balances[key] = self.balances.get(key, 0) + atomic
                    new = self.balances[key]
                return {"provider": provider, "credited_usd": float(fmt_usd(atomic)), "balance_usd": new / 1e6}

            return self._paid(request, provider=provider, dataset=None, amount=atomic,
                              description=f"Prepaid balance top-up of ${fmt_usd(atomic)} at {p.name}", deliver=credit)

        return app
