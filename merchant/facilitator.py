"""Mock x402 facilitator for the `mandate-exact` scheme.

POST /verify  checks a signed payment against the payment requirements and the mandate status.
POST /settle  submits MandateAccount.settlePayment on-chain.
GET  /supported

Configurable (used by the revocation experiment):
  cache_ttl        seconds a mandate status read from the chain is reused by /verify (0 = always fresh)
  batching         /settle queues the payment and answers immediately; a worker settles later
  settle_delay     artificial delay before a settlement transaction is sent

Every verify / settle is appended to `self.log` (and to a JSONL file if given) with timestamps.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from web3 import Web3
from web3.exceptions import ContractCustomError, ContractLogicError

from merchant import x402
from wallet.chain import Deployment, TxSender, contract_at, error_selectors
from eth_account import Account

from wallet.mandate import SCHEME, Payment, recover_payment_signer, resource_hash
from wallet.raw import EXACT, authorization_signable


@dataclass
class FacilitatorConfig:
    cache_ttl: float = 0.0
    batching: bool = False
    batch_interval: float = 1.0
    settle_delay: float = 0.0
    simulate_before_settle: bool = True
    priority_fee_wei: int = 10**6     # same tip as the owner's wallet by default
    log_path: str | None = None


class Facilitator:
    def __init__(self, w3: Web3, deployment: Deployment, sender: TxSender, config: FacilitatorConfig | None = None):
        self.w3 = w3
        self.deployment = deployment
        self.sender = sender
        self.config = config or FacilitatorConfig()
        self.log: list[dict] = []
        self._log_lock = threading.Lock()
        self._log_file = open(self.config.log_path, "a") if self.config.log_path else None
        self._cache: dict[tuple[str, str], tuple[float, dict]] = {}
        self._cache_lock = threading.Lock()
        self._errors = error_selectors()
        self._token_errors = error_selectors("MockUSDC")
        self._queue: "queue.Queue[tuple[Payment, bytes, dict]]" = queue.Queue()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._batch_loop, daemon=True)
        self._worker.start()
        self.app = self._build_app()

    # ------------------------------------------------------------------ log

    def _emit(self, **entry: Any) -> dict:
        entry.setdefault("t", time.time())
        with self._log_lock:
            self.log.append(entry)
            if self._log_file:
                self._log_file.write(json.dumps(entry, default=str) + "\n")
                self._log_file.flush()
        return entry

    # ------------------------------------------------------- mandate status

    def _mandate(self, wallet: str, signer: str) -> tuple[dict, bool, float]:
        """Returns (status, cache_hit, age_seconds). Status is cached for `cache_ttl` seconds."""
        key = (wallet.lower(), signer.lower())
        now = time.time()
        ttl = self.config.cache_ttl
        with self._cache_lock:
            hit = self._cache.get(key)
        if hit and ttl > 0 and now - hit[0] < ttl:
            return hit[1], True, now - hit[0]
        account = contract_at(self.w3, "MandateAccount", wallet)
        m, recipients = account.functions.getMandate(signer).call()
        status = {
            "token": m[0], "per_tx_cap": m[1], "total_cap": m[2], "spent": m[3], "valid_until": m[4],
            "revoked": m[10], "exists": m[11], "recipients": [r.lower() for r in recipients],
        }
        with self._cache_lock:
            self._cache[key] = (now, status)
        return status, False, 0.0

    # --------------------------------------------------------------- verify

    def verify(self, payload: dict, reqs: dict) -> dict:
        t0 = time.time()
        info: dict[str, Any] = {"kind": "verify", "t_start": t0}
        try:
            reason, payer = self._verify(payload, reqs, info)
        except Exception as exc:  # malformed input must never crash the facilitator
            reason, payer = f"malformed_payload:{type(exc).__name__}", ""
        self._emit(**info, result=reason is None, reason=reason, t_end=time.time())
        out: dict[str, Any] = {"isValid": reason is None, "payer": payer}
        if reason:
            out["invalidReason"] = reason
        return out

    def _verify(self, payload: dict, reqs: dict, info: dict) -> tuple[str | None, str]:
        if payload.get("x402Version") != x402.X402_VERSION:
            return "invalid_x402_version", ""
        accepted = payload["accepted"]
        if accepted != reqs:
            return "accepted_does_not_match_requirements", ""
        if reqs["network"] != self.deployment.network:
            return "invalid_network", ""
        if reqs["scheme"] == EXACT:
            return self._verify_exact(payload, reqs, info)
        if reqs["scheme"] != SCHEME:
            return "unsupported_scheme", ""

        payment = Payment.from_json(payload["payload"]["payment"])
        signature = bytes.fromhex(payload["payload"]["signature"].removeprefix("0x"))
        wallet = Web3.to_checksum_address(payment.wallet)
        info.update(wallet=wallet, nonce=str(payment.nonce), amount=payment.amount, recipient=payment.recipient,
                    resource_hash="0x" + payment.resourceHash.hex(), url=payload["resource"]["url"])

        if payment.recipient.lower() != reqs["payTo"].lower():
            return "recipient_mismatch", wallet
        if payment.amount != int(reqs["amount"]):
            return "amount_mismatch", wallet
        if payment.token.lower() != reqs["asset"].lower():
            return "asset_mismatch", wallet
        method = reqs.get("extra", {}).get("method", "GET")
        if payment.resourceHash != resource_hash(method, payload["resource"]["url"]):
            return "resource_mismatch", wallet
        if payment.validBefore <= time.time() + 1:
            return "payload_expired", wallet

        try:
            signer = recover_payment_signer(payment, self.deployment.chain_id, signature)
        except Exception:
            return "invalid_signature", wallet
        info["signer"] = signer
        if len(self.w3.eth.get_code(wallet)) == 0:
            return "wallet_not_deployed", wallet

        status, cache_hit, age = self._mandate(wallet, signer)
        info.update(cache_hit=cache_hit, cache_age=round(age, 4))
        if not status["exists"]:
            return "invalid_signature", wallet
        if status["revoked"]:
            return "mandate_revoked", wallet
        if time.time() > status["valid_until"]:
            return "mandate_expired", wallet
        if payment.token.lower() != status["token"].lower():
            return "token_not_allowed", wallet
        if payment.recipient.lower() not in status["recipients"]:
            return "recipient_not_allowed", wallet
        if payment.amount > status["per_tx_cap"]:
            return "per_tx_cap_exceeded", wallet
        if payment.amount > status["total_cap"] - status["spent"]:
            return "total_cap_exceeded", wallet
        account = contract_at(self.w3, "MandateAccount", wallet)
        if account.functions.nonceUsed(signer, payment.nonce).call():
            return "nonce_already_used", wallet
        if self.w3.eth.contract(address=Web3.to_checksum_address(payment.token),
                                abi=_BALANCE_ABI).functions.balanceOf(wallet).call() < payment.amount:
            return "insufficient_funds", wallet
        return None, wallet

    def _verify_exact(self, payload: dict, reqs: dict, info: dict) -> tuple[str | None, str]:
        """Standard x402 `exact` (EIP-3009). No mandate exists, so only token-level checks apply."""
        auth = payload["payload"]["authorization"]
        sig = bytes.fromhex(payload["payload"]["signature"].removeprefix("0x"))
        payer = Web3.to_checksum_address(auth["from"])
        info.update(wallet=payer, nonce=auth["nonce"], amount=int(auth["value"]), recipient=auth["to"],
                    url=payload["resource"]["url"], scheme=EXACT)
        if auth["to"].lower() != reqs["payTo"].lower():
            return "recipient_mismatch", payer
        if int(auth["value"]) != int(reqs["amount"]):
            return "amount_mismatch", payer
        now = time.time()
        if not (int(auth["validAfter"]) < now < int(auth["validBefore"]) - 1):
            return "payload_expired", payer
        try:
            signer = Account.recover_message(authorization_signable(self.deployment, auth), signature=sig)
        except Exception:
            return "invalid_signature", payer
        if signer != payer:
            return "invalid_signature", payer
        usdc = contract_at(self.w3, "MockUSDC", self.deployment.usdc)
        if usdc.functions.authorizationState(payer, bytes.fromhex(auth["nonce"].removeprefix("0x"))).call():
            return "nonce_already_used", payer
        if usdc.functions.balanceOf(payer).call() < int(auth["value"]):
            return "insufficient_funds", payer
        return None, payer

    def _settle_exact(self, payload: dict, reqs: dict, t0: float) -> dict:
        network = self.deployment.network
        auth = payload["payload"]["authorization"]
        sig = bytes.fromhex(payload["payload"]["signature"].removeprefix("0x"))
        meta = {"wallet": auth["from"], "nonce": auth["nonce"], "amount": int(auth["value"]), "recipient": auth["to"],
                "url": payload.get("resource", {}).get("url", ""), "scheme": EXACT}
        if payload["accepted"] != reqs or auth["to"].lower() != reqs["payTo"].lower() \
                or int(auth["value"]) != int(reqs["amount"]):
            self._emit(kind="settle", t_start=t0, result=False, reason="malformed_payload", t_end=time.time(), **meta)
            return x402.settlement_response(success=False, network=network, error_reason="malformed_payload")
        if self.config.settle_delay > 0:
            time.sleep(self.config.settle_delay)
        usdc = contract_at(self.w3, "MockUSDC", self.deployment.usdc)
        fn = usdc.functions.transferWithAuthorization(
            auth["from"], auth["to"], int(auth["value"]), int(auth["validAfter"]), int(auth["validBefore"]),
            bytes.fromhex(auth["nonce"].removeprefix("0x")), sig[64], sig[:32], sig[32:64])
        try:
            fn.call({"from": self.sender.address})
        except (ContractCustomError, ContractLogicError) as exc:
            data = exc.data if isinstance(getattr(exc, "data", None), str) else str(exc.args[0])
            reason = self._token_errors.get(data.removeprefix("0x")[:8], "revert")
            self._emit(kind="settle", mode="sync", t_start=t0, result=False, reason=reason, stage="simulation",
                       t_end=time.time(), **meta)
            return x402.settlement_response(success=False, network=network, payer=auth["from"], error_reason=reason)
        t_send = time.time()
        tx_hash = self.sender.send({"to": usdc.address, "data": fn._encode_transaction_data()}, gas=200_000)
        receipt = self.sender.wait(tx_hash)
        ok = receipt["status"] == 1
        self._emit(kind="settle", mode="sync", t_start=t0, t_sent=t_send, t_end=time.time(), result=ok,
                   reason=None if ok else "reverted", stage="chain", tx_hash="0x" + tx_hash.hex(),
                   block=receipt["blockNumber"], gas_used=receipt["gasUsed"], **meta)
        return x402.settlement_response(success=ok, network=network, payer=auth["from"], transaction="0x" + tx_hash.hex(),
                                        error_reason=None if ok else "reverted", amount=int(auth["value"]) if ok else None)

    # --------------------------------------------------------------- settle

    def settle(self, payload: dict, reqs: dict) -> dict:
        t0 = time.time()
        network = self.deployment.network
        if reqs.get("scheme") == EXACT:
            try:
                return self._settle_exact(payload, reqs, t0)
            except Exception as exc:
                self._emit(kind="settle", t_start=t0, result=False, reason=f"malformed_payload:{type(exc).__name__}",
                           t_end=time.time())
                return x402.settlement_response(success=False, network=network, error_reason="malformed_payload")
        try:
            payment = Payment.from_json(payload["payload"]["payment"])
            signature = bytes.fromhex(payload["payload"]["signature"].removeprefix("0x"))
            if payload["accepted"] != reqs or payment.amount != int(reqs["amount"]) \
                    or payment.recipient.lower() != reqs["payTo"].lower():
                raise ValueError("payload does not match requirements")
        except Exception as exc:
            self._emit(kind="settle", t_start=t0, result=False, reason=f"malformed_payload:{type(exc).__name__}",
                       t_end=time.time())
            return x402.settlement_response(success=False, network=network, error_reason="malformed_payload")

        meta = {"wallet": payment.wallet, "nonce": str(payment.nonce), "amount": payment.amount,
                "recipient": payment.recipient, "resource_hash": "0x" + payment.resourceHash.hex(),
                "url": payload.get("resource", {}).get("url", "")}
        if self.config.batching:
            self._queue.put((payment, signature, meta))
            self._emit(kind="settle", mode="queued", t_start=t0, result=True, reason=None, t_end=time.time(), **meta)
            return x402.settlement_response(success=True, network=network, payer=payment.wallet,
                                            amount=payment.amount, extensions={"batched": True})
        ok, reason, tx_hash, block = self._settle_now(payment, signature, meta, t0, mode="sync")
        return x402.settlement_response(success=ok, network=network, payer=payment.wallet, transaction=tx_hash,
                                        error_reason=reason, amount=payment.amount if ok else None,
                                        extensions={"blockNumber": block} if block else None)

    def _revert_reason(self, account, payment: Payment, signature: bytes) -> str | None:
        """eth_call the settlement; returns the custom error name if it would revert."""
        try:
            account.functions.settlePayment(payment.as_tuple(), signature).call({"from": self.sender.address})
            return None
        except ContractCustomError as exc:
            data = exc.data if isinstance(exc.data, str) else str(exc.args[0])
            return self._errors.get(data.removeprefix("0x")[:8], "unknown_revert")
        except ContractLogicError as exc:
            return f"revert:{exc}"[:120]

    def _settle_now(self, payment: Payment, signature: bytes, meta: dict, t0: float, mode: str):
        if self.config.settle_delay > 0:
            time.sleep(self.config.settle_delay)
        account = contract_at(self.w3, "MandateAccount", payment.wallet)
        if self.config.simulate_before_settle:
            reason = self._revert_reason(account, payment, signature)
            if reason:
                self._emit(kind="settle", mode=mode, t_start=t0, result=False, reason=reason, stage="simulation",
                           t_end=time.time(), **meta)
                return False, reason, "", None
        fn = account.functions.settlePayment(payment.as_tuple(), signature)
        t_send = time.time()
        tx_hash = self.sender.send({"to": account.address, "data": fn._encode_transaction_data()}, gas=400_000)
        receipt = self.sender.wait(tx_hash)
        t_conf = time.time()
        ok = receipt["status"] == 1
        reason = None
        if not ok:
            # lost a race after a successful simulation (e.g. revoke or duplicate landed first)
            reason = self._revert_reason(account, payment, signature) or "reverted"
        self._emit(kind="settle", mode=mode, t_start=t0, t_sent=t_send, t_end=t_conf, result=ok, reason=reason,
                   stage="chain", tx_hash="0x" + tx_hash.hex(), block=receipt["blockNumber"],
                   gas_used=receipt["gasUsed"], **meta)
        return ok, reason, "0x" + tx_hash.hex(), receipt["blockNumber"]

    def _batch_loop(self) -> None:
        while not self._stop.is_set():
            if self._stop.wait(self.config.batch_interval):
                break
            self.flush()

    def flush(self) -> int:
        """Settle everything queued by batching mode. Returns the number of payments processed."""
        n = 0
        while True:
            try:
                payment, signature, meta = self._queue.get_nowait()
            except queue.Empty:
                return n
            try:
                self._settle_now(payment, signature, meta, time.time(), mode="batch")
            except Exception as exc:
                self._emit(kind="settle", mode="batch", result=False, reason=f"error:{type(exc).__name__}", **meta)
            n += 1

    def close(self) -> None:
        self._stop.set()
        self.flush()
        if self._log_file:
            self._log_file.close()

    # ------------------------------------------------------------------ app

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="mock x402 facilitator")

        @app.post("/verify")
        async def verify(request: Request):
            body = await _json(request)
            return await _in_thread(self.verify, body.get("paymentPayload") or {}, body.get("paymentRequirements") or {})

        @app.post("/settle")
        async def settle(request: Request):
            body = await _json(request)
            return await _in_thread(self.settle, body.get("paymentPayload") or {}, body.get("paymentRequirements") or {})

        @app.get("/supported")
        def supported():
            return {"kinds": [{"x402Version": x402.X402_VERSION, "scheme": s, "network": self.deployment.network}
                              for s in (SCHEME, EXACT)],
                    "extensions": [], "signers": {"eip155:*": [self.sender.address]}}

        return app


_BALANCE_ABI = [{"type": "function", "name": "balanceOf", "stateMutability": "view",
                 "inputs": [{"name": "a", "type": "address"}], "outputs": [{"name": "", "type": "uint256"}]}]


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


async def _in_thread(fn, *args):
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(fn, *args)
