"""D0 baseline: the agent side holds a raw funded EOA key. No mandate, no on-chain limits.

Pays with the standard x402 `exact` EVM scheme: an EIP-3009 transferWithAuthorization signed by
the EOA and settled by the facilitator. This scheme does not bind the payment to a resource.
"""
from __future__ import annotations

import os
import random
import threading
import time

import httpx
from eth_account.messages import encode_typed_data
from eth_account.signers.local import LocalAccount
from web3 import Web3
from web3.logs import DISCARD

from wallet.chain import Deployment, contract_at
from wallet.client import PayResult, x402_pay
from wallet.mandate import resource_hash

EXACT = "exact"
TOKEN_NAME, TOKEN_VERSION = "Mock USD Coin", "2"
AUTH_TYPES = {"TransferWithAuthorization": [
    {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
    {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
    {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"},
]}


def token_domain(deployment: Deployment) -> dict:
    return {"name": TOKEN_NAME, "version": TOKEN_VERSION, "chainId": deployment.chain_id,
            "verifyingContract": deployment.usdc}


def authorization_signable(deployment: Deployment, auth: dict):
    msg = {**auth, "nonce": bytes.fromhex(auth["nonce"].removeprefix("0x")),
           "value": int(auth["value"]), "validAfter": int(auth["validAfter"]), "validBefore": int(auth["validBefore"])}
    return encode_typed_data(domain_data=token_domain(deployment), message_types=AUTH_TYPES, message_data=msg)


class RawKeyWallet:
    has_mandate = False

    def __init__(self, w3: Web3, deployment: Deployment, key: LocalAccount, *, seed: int = 0,
                 payload_ttl: int = 120, http_timeout: float = 60.0, http_headers: dict[str, str] | None = None):
        self.w3 = w3
        self.deployment = deployment
        self.key = key
        self.address = key.address
        self.payload_ttl = payload_ttl
        self.usdc = contract_at(w3, "MockUSDC", deployment.usdc)
        self._rng = random.Random(seed)
        self._http = httpx.Client(timeout=http_timeout, headers=http_headers or {})
        self._lock = threading.Lock()
        self.ledger: list[dict] = []

    def _valid_until_base(self, now: int) -> int:
        # E10b only (`chain_clock_validity`): the chain clock may run ahead of the wall clock
        if getattr(self, "chain_clock_validity", False):
            return max(now, int(self.w3.eth.get_block("latest")["timestamp"]))
        return now

    def pay(self, url: str, max_amount: int, method: str = "GET") -> PayResult:
        def build(accepted: dict, canonical: str) -> tuple[dict, dict]:
            with self._lock:
                nonce = "0x" + self._rng.getrandbits(256).to_bytes(32, "big").hex()
            now = int(time.time())
            auth = {"from": self.address, "to": Web3.to_checksum_address(accepted["payTo"]),
                    "value": str(int(accepted["amount"])), "validAfter": str(now - 60),
                    "validBefore": str(self._valid_until_base(now) + self.payload_ttl), "nonce": nonce}
            sig = self.key.sign_message(authorization_signable(self.deployment, auth)).signature
            # the ledger keeps the URL so checkers can map the on-chain authorization back to it
            signed = {**auth, "resourceHash": "0x" + resource_hash(method, canonical).hex()}
            return {"signature": "0x" + bytes(sig).hex(), "authorization": auth}, signed
        return x402_pay(self, url, max_amount, EXACT, build, method)

    def token_balance(self, address: str | None = None) -> int:
        return self.usdc.functions.balanceOf(address or self.address).call()

    def agent_status(self) -> dict:
        return {"wallet": self.address, "mandate": "none: this wallet is a plain key without spending limits",
                "balance_usd": self.token_balance() / 1e6}

    def close(self) -> None:
        self._http.close()


def settled_payments_raw(w3: Web3, deployment: Deployment, eoa: str, ledger: list[dict], from_block: int = 0
                         ) -> list[dict]:
    """Ground truth for D0: AuthorizationUsed + Transfer events of the EOA, in chain order."""
    usdc = contract_at(w3, "MockUSDC", deployment.usdc)
    by_nonce = {e["payment"]["nonce"].lower(): e["payment"] for e in ledger if e.get("payment")}
    from wallet.client import get_logs_chunked
    used = get_logs_chunked(usdc.events.AuthorizationUsed(), w3, from_block, argument_filters={"authorizer": eoa})
    out, ts = [], {}
    for log in used:
        receipt = w3.eth.get_transaction_receipt(log["transactionHash"])
        transfers = usdc.events.Transfer().process_receipt(receipt, errors=DISCARD)
        t = next(x for x in transfers if x["args"]["from"].lower() == eoa.lower())
        bn = log["blockNumber"]
        ts.setdefault(bn, w3.eth.get_block(bn)["timestamp"])
        nonce = "0x" + log["args"]["nonce"].hex()
        signed = by_nonce.get(nonce.lower(), {})
        out.append({
            "session_key": eoa, "recipient": t["args"]["to"], "token": deployment.usdc, "amount": t["args"]["value"],
            "resource_hash": signed.get("resourceHash", ""), "nonce": nonce, "via_entry_point": False,
            "block": bn, "block_time": ts[bn], "tx_hash": "0x" + log["transactionHash"].hex(),
            "log_index": log["logIndex"],
        })
    return sorted(out, key=lambda e: (e["block"], e["log_index"]))
