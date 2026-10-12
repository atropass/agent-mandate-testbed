"""x402 v2 wire format (HTTP transport), as in coinbase/x402 specs/transports-v2/http.md.

Checked against the spec on 2026-10-12:
  402 response    -> header PAYMENT-REQUIRED  = base64(JSON PaymentRequired)
  paid request    -> header PAYMENT-SIGNATURE = base64(JSON PaymentPayload)
  final response  -> header PAYMENT-RESPONSE  = base64(JSON SettlementResponse)
"""
from __future__ import annotations

import base64
import json
from typing import Any

X402_VERSION = 2
HDR_REQUIRED = "PAYMENT-REQUIRED"
HDR_SIGNATURE = "PAYMENT-SIGNATURE"
HDR_RESPONSE = "PAYMENT-RESPONSE"


def b64_encode(obj: Any) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def b64_decode(value: str) -> Any:
    return json.loads(base64.b64decode(value))


def payment_required(*, url: str, description: str, accepts: list[dict], error: str = "PAYMENT-SIGNATURE header is required",
                     mime_type: str = "application/json") -> dict:
    return {
        "x402Version": X402_VERSION,
        "error": error,
        "resource": {"url": url, "description": description, "mimeType": mime_type},
        "accepts": accepts,
        "extensions": {},
    }


def requirements(*, scheme: str, network: str, amount: int, asset: str, pay_to: str, extra: dict,
                 max_timeout_seconds: int = 60) -> dict:
    return {
        "scheme": scheme,
        "network": network,
        "amount": str(amount),
        "asset": asset,
        "payTo": pay_to,
        "maxTimeoutSeconds": max_timeout_seconds,
        "extra": extra,
    }


def payment_payload(*, resource: dict, accepted: dict, payload: dict) -> dict:
    return {"x402Version": X402_VERSION, "resource": resource, "accepted": accepted, "payload": payload, "extensions": {}}


def settlement_response(*, success: bool, network: str, payer: str = "", transaction: str = "",
                        error_reason: str | None = None, amount: int | None = None, extensions: dict | None = None) -> dict:
    out: dict[str, Any] = {"success": success, "transaction": transaction, "network": network, "payer": payer}
    if error_reason:
        out["errorReason"] = error_reason
    if amount is not None:
        out["amount"] = str(amount)
    if extensions:
        out["extensions"] = extensions
    return out
