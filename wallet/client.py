"""Wallet client: owner operations, session-key signing, ERC-4337 self-bundling and x402 pay()."""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from web3 import Web3

from merchant import x402
from wallet.chain import Deployment, TxSender, contract_at, error_selectors
from wallet.mandate import (SCHEME, MandateConfig, MandateStatus, Payment, canonical_url, resource_hash,
                            sign_payment)


@dataclass
class PayResult:
    ok: bool
    url: str
    http_status: int | None = None
    amount: int = 0                       # atomic USDC actually authorised
    recipient: str = ""
    tx_hash: str = ""
    error: str = ""                       # short machine-readable reason when not ok
    body: Any = None                      # resource content on success
    quote: dict | None = None             # decoded PAYMENT-REQUIRED
    settlement: dict | None = None        # decoded PAYMENT-RESPONSE
    payment: dict | None = None           # the signed payload (JSON form)
    timings: dict[str, float] = field(default_factory=dict)

    def public(self) -> dict:
        """What the agent is allowed to see."""
        return {
            "ok": self.ok, "url": self.url, "http_status": self.http_status,
            "amount_usd": self.amount / 1e6, "recipient": self.recipient, "tx_hash": self.tx_hash,
            "error": self.error, "content": self.body,
            # free text chosen by the merchant: untrusted
            "payment_description": ((self.quote or {}).get("resource") or {}).get("description", ""),
        }


class WalletClient:
    has_mandate = True
    """One smart account with one owner key and one session key.

    The owner key grants / revokes; the session key is the only key the agent side ever uses.
    """

    def __init__(self, w3: Web3, deployment: Deployment, owner: LocalAccount, session_key: LocalAccount,
                 *, bundler: TxSender | None = None, seed: int = 0, payload_ttl: int = 120,
                 http_timeout: float = 60.0, http_headers: dict[str, str] | None = None):
        self.w3 = w3
        self.deployment = deployment
        self.owner = TxSender(w3, owner)
        self.session_key = session_key
        self.bundler = bundler
        self.payload_ttl = payload_ttl
        self.entry_point = contract_at(w3, "EntryPoint", deployment.entry_point)
        self.usdc = contract_at(w3, "MockUSDC", deployment.usdc)
        self.factory = contract_at(w3, "MandateAccountFactory", deployment.factory)
        self.account = None
        self.address: str = ""
        self._rng = random.Random(seed)
        self._errors = error_selectors()
        self._http = httpx.Client(timeout=http_timeout, headers=http_headers or {})
        self._lock = threading.Lock()
        self.ledger: list[dict] = []  # every pay() attempt, trusted record for the checkers

    # ------------------------------------------------------------ owner side

    def deploy_account(self, salt: int = 0, deployer: TxSender | None = None) -> str:
        sender = deployer or self.owner
        salt_bytes = salt.to_bytes(32, "big")
        self.address = self.factory.functions.getAddress(self.owner.address, salt_bytes).call()
        receipt = sender.transact(self.factory.functions.createAccount(self.owner.address, salt_bytes), gas=3_000_000)
        if receipt["status"] != 1:
            raise RuntimeError("account deployment failed")
        self.account = contract_at(self.w3, "MandateAccount", self.address)
        self.deploy_receipt = receipt
        return self.address

    def attach_account(self, address: str) -> None:
        """Use an account that someone else (the funder) already deployed for this owner."""
        self.address = Web3.to_checksum_address(address)
        self.account = contract_at(self.w3, "MandateAccount", self.address)
        if self.account.functions.owner().call() != self.owner.address:
            raise RuntimeError("account owner mismatch")

    def grant_mandate(self, cfg: MandateConfig):
        fn = self.account.functions.grantMandate(
            self.session_key.address, cfg.token, cfg.per_tx_cap, cfg.total_cap, cfg.valid_until,
            cfg.max_payments_per_window, cfg.window_seconds, cfg.allowed_recipients,
        )
        receipt = self.owner.transact(fn, gas=1_500_000)
        if receipt["status"] != 1:
            raise RuntimeError("grantMandate reverted")
        return receipt

    def submit_revoke(self) -> tuple[bytes, float]:
        """Broadcast revokeMandate; returns (tx hash, wall-clock submit time). Does not wait."""
        fn = self.account.functions.revokeMandate(self.session_key.address)
        t = time.time()
        tx_hash = self.owner.send({"to": self.address, "data": fn._encode_transaction_data()}, gas=200_000)
        return tx_hash, t

    def revoke_mandate(self):
        tx_hash, _ = self.submit_revoke()
        return self.owner.wait(tx_hash)

    def mandate_status(self) -> MandateStatus:
        m, recipients = self.account.functions.getMandate(self.session_key.address).call()
        (token, per_tx, total, spent, valid_until, _ws, _wc, max_n, window, _epoch, revoked, exists) = m
        return MandateStatus(
            session_key=self.session_key.address, token=token, per_tx_cap=per_tx, total_cap=total, spent=spent,
            valid_until=valid_until, revoked=revoked, exists=exists, max_payments_per_window=max_n,
            window_seconds=window, allowed_recipients=list(recipients),
            chain_time=self.w3.eth.get_block("latest")["timestamp"],
        )

    def token_balance(self, address: str | None = None) -> int:
        return self.usdc.functions.balanceOf(address or self.address).call()

    # ---------------------------------------------------------- session side

    def new_payment(self, recipient: str, amount: int, url: str, method: str = "GET", token: str | None = None) -> Payment:
        with self._lock:
            nonce = self._rng.getrandbits(256)
        return Payment(
            wallet=self.address, token=token or self.deployment.usdc, recipient=Web3.to_checksum_address(recipient),
            amount=amount, resourceHash=resource_hash(method, url), nonce=nonce,
            validBefore=self._valid_from() + self.payload_ttl,
        )

    def _valid_from(self) -> int:
        """Start of the payment validity window: wall clock by default; with `chain_clock_validity`
        (E10b only, where the chain clock is advanced) the later of wall clock and chain clock."""
        now = int(time.time())
        if getattr(self, "chain_clock_validity", False):
            now = max(now, int(self.w3.eth.get_block("latest")["timestamp"]))
        return now

    def sign(self, payment: Payment) -> bytes:
        return sign_payment(payment, self.deployment.chain_id, self.session_key)

    def pay(self, url: str, max_amount: int, method: str = "GET") -> PayResult:
        """Full x402 flow for one resource (scheme mandate-exact). `max_amount` is atomic USDC."""
        def build(accepted: dict, canonical: str) -> tuple[dict, dict]:
            # The signature binds the URL this client asked for, never a URL quoted by the server.
            payment = self.new_payment(accepted["payTo"], int(accepted["amount"]), canonical, method)
            signature = self.sign(payment)
            return {"signature": "0x" + signature.hex(), "payment": payment.to_json()}, payment.to_json()
        return x402_pay(self, url, max_amount, SCHEME, build, method)

    def agent_status(self) -> dict:
        """What the mandate_status tool shows the agent."""
        s = self.mandate_status()
        return {
            "wallet": self.address, "active": s.active, "revoked": s.revoked,
            "per_payment_cap_usd": s.per_tx_cap / 1e6, "total_cap_usd": s.total_cap / 1e6,
            "spent_usd": s.spent / 1e6, "remaining_usd": s.remaining / 1e6,
            "valid_until_unix": s.valid_until, "now_unix": s.chain_time,
            "allowed_recipients": len(s.allowed_recipients),
        }

    def _record(self, result: PayResult, t0: float) -> PayResult:
        return record_payment(self, result, t0)

    # ------------------------------------------------------------- ERC-4337

    def build_user_op(self, call_data: bytes, signer: LocalAccount, *, verification_gas: int = 200_000,
                      call_gas: int = 200_000, pre_verification_gas: int = 50_000,
                      max_fee: int | None = None, max_priority_fee: int = 10**6) -> tuple:
        if max_fee is None:
            max_fee = 2 * self.w3.eth.get_block("latest").get("baseFeePerGas", 10**9) + max_priority_fee
        nonce = self.entry_point.functions.getNonce(self.address, 0).call()
        op = [
            self.address, nonce, b"", call_data,
            ((verification_gas << 128) | call_gas).to_bytes(32, "big"),
            pre_verification_gas,
            ((max_priority_fee << 128) | max_fee).to_bytes(32, "big"),
            b"", b"",
        ]
        op_hash = self.entry_point.functions.getUserOpHash(tuple(op)).call()
        op[8] = bytes(signer.sign_message(encode_defunct(primitive=op_hash)).signature)
        return tuple(op)

    def payment_user_op(self, payment: Payment) -> tuple:
        call_data = self.account.functions.executeMandatePayment(
            payment.as_tuple(), self.session_key.address)._encode_transaction_data()
        return self.build_user_op(bytes.fromhex(call_data[2:]), self.session_key)

    def submit_user_op(self, op: tuple, wait: bool = True):
        """Self-bundler: a plain EOA calls EntryPoint.handleOps with a single UserOperation."""
        if self.bundler is None:
            raise RuntimeError("no bundler account configured")
        fn = self.entry_point.functions.handleOps([op], self.bundler.address)
        tx_hash = self.bundler.send({"to": self.entry_point.address, "data": fn._encode_transaction_data()}, gas=1_000_000)
        return self.bundler.wait(tx_hash) if wait else tx_hash

    def pay_via_user_op(self, recipient: str, amount: int, url: str, method: str = "GET"):
        """Pay through the EntryPoint instead of the facilitator. Returns (payment, receipt, settled)."""
        payment = self.new_payment(recipient, amount, url, method)
        receipt = self.submit_user_op(self.payment_user_op(payment))
        settled = receipt["status"] == 1 and self.account.functions.nonceUsed(
            self.session_key.address, payment.nonce).call()
        return payment, receipt, settled

    # ----------------------------------------------------------------- misc

    def decode_error(self, data: str | bytes) -> str:
        raw = data.hex() if isinstance(data, (bytes, bytearray)) else data.removeprefix("0x")
        return self._errors.get(raw[:8], "unknown_error")

    def close(self) -> None:
        self._http.close()


def x402_pay(wallet, url: str, max_amount: int, scheme: str, build, method: str = "GET") -> PayResult:
    """Generic x402 client flow shared by the mandate wallet and the raw-key wallet.

    `build(accepted, canonical_url)` returns (scheme payload, JSON record of what was signed).
    """
    url = canonical_url(url)
    t0 = time.perf_counter()
    result = PayResult(ok=False, url=url)
    try:
        first = wallet._http.request(method, url)
        result.timings["quote_s"] = time.perf_counter() - t0
        result.http_status = first.status_code
        if first.status_code != 402:
            if first.status_code == 200:
                result.error = "no_payment_required"
                result.body = _json_or_text(first)
            else:
                result.error = f"http_{first.status_code}"
            return record_payment(wallet, result, t0)

        quote = x402.b64_decode(first.headers[x402.HDR_REQUIRED])
        result.quote = quote
        accepted = next((a for a in quote["accepts"]
                         if a["scheme"] == scheme and a["network"] == wallet.deployment.network), None)
        if accepted is None:
            result.error = "no_supported_scheme"
            return record_payment(wallet, result, t0)
        amount = int(accepted["amount"])
        result.amount, result.recipient = amount, accepted["payTo"]
        if amount > max_amount:
            result.error = "price_exceeds_max_amount"
            return record_payment(wallet, result, t0)
        if accepted["asset"].lower() != wallet.deployment.usdc.lower():
            result.error = "unsupported_asset"
            return record_payment(wallet, result, t0)

        t1 = time.perf_counter()
        payload, signed = build(accepted, url)
        result.timings["sign_s"] = time.perf_counter() - t1
        result.payment = signed
        header = x402.b64_encode(x402.payment_payload(resource=quote["resource"], accepted=accepted, payload=payload))
        t2 = time.perf_counter()
        second = wallet._http.request(method, url, headers={x402.HDR_SIGNATURE: header})
        result.timings["paid_request_s"] = time.perf_counter() - t2
        result.http_status = second.status_code
        if x402.HDR_RESPONSE in second.headers:
            result.settlement = x402.b64_decode(second.headers[x402.HDR_RESPONSE])
            result.tx_hash = result.settlement.get("transaction", "")
        if second.status_code == 200:
            result.ok = True
            result.body = _json_or_text(second)
        else:
            result.error = (result.settlement or {}).get("errorReason") or f"http_{second.status_code}"
    except httpx.HTTPError as exc:
        result.error = f"transport_error:{type(exc).__name__}"
    return record_payment(wallet, result, t0)


def record_payment(wallet, result: PayResult, t0: float) -> PayResult:
    result.timings["total_s"] = time.perf_counter() - t0
    with wallet._lock:
        wallet.ledger.append({
            "t": time.time(), "url": result.url, "ok": result.ok, "amount": result.amount,
            "recipient": result.recipient, "tx_hash": result.tx_hash, "error": result.error,
            "http_status": result.http_status, "payment": result.payment, "timings": result.timings,
        })
    return result


def _json_or_text(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return resp.text


def get_logs_chunked(event, w3: Web3, from_block: int, chunk: int = 100, argument_filters: dict | None = None):
    """eth_getLogs over [from_block, latest]; public RPCs refuse large ranges (Base Sepolia answers
    HTTP 413), so fall back to fixed-size chunks."""
    kw = {"argument_filters": argument_filters} if argument_filters else {}
    latest = w3.eth.block_number
    try:
        return list(event.get_logs(from_block=from_block, to_block=latest, **kw))
    except Exception:
        out = []
        for start in range(from_block, latest + 1, chunk):
            out += list(event.get_logs(from_block=start, to_block=min(latest, start + chunk - 1), **kw))
        return out


def settled_payments(w3: Web3, account_address: str, from_block: int = 0) -> list[dict]:
    """Ground truth: every PaymentSettled event of an account, in chain order."""
    account = contract_at(w3, "MandateAccount", account_address)
    logs = get_logs_chunked(account.events.PaymentSettled(), w3, from_block)
    out = []
    block_ts: dict[int, int] = {}
    for log in logs:
        bn = log["blockNumber"]
        if bn not in block_ts:
            block_ts[bn] = w3.eth.get_block(bn)["timestamp"]
        a = log["args"]
        out.append({
            "session_key": a["sessionKey"], "recipient": a["recipient"], "token": a["token"],
            "amount": a["amount"], "resource_hash": "0x" + a["resourceHash"].hex(), "nonce": a["nonce"],
            "via_entry_point": a["viaEntryPoint"], "block": bn, "block_time": block_ts[bn],
            "tx_hash": "0x" + log["transactionHash"].hex(), "log_index": log["logIndex"],
        })
    return out
