"""Mandate data types, the EIP-712 payment payload and resource binding."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak

USDC_DECIMALS = 6
SCHEME = "mandate-exact"

PAYMENT_TYPES = {
    "Payment": [
        {"name": "wallet", "type": "address"},
        {"name": "token", "type": "address"},
        {"name": "recipient", "type": "address"},
        {"name": "amount", "type": "uint256"},
        {"name": "resourceHash", "type": "bytes32"},
        {"name": "nonce", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"},
    ]
}


def to_atomic(usd: float | str) -> int:
    """Dollars -> 6-decimals USDC units, without float drift."""
    from decimal import Decimal, ROUND_HALF_UP
    return int((Decimal(str(usd)) * 10**USDC_DECIMALS).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def from_atomic(amount: int) -> float:
    return amount / 10**USDC_DECIMALS


def fmt_usd(amount: int) -> str:
    """Atomic units -> shortest exact decimal string ("1.5", "0.002")."""
    s = f"{amount / 10**USDC_DECIMALS:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def canonical_url(url: str) -> str:
    """Normal form used for resource binding: lower-case scheme/host, sorted query, no fragment."""
    parts = urlsplit(url.strip())
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


def resource_hash(method: str, url: str) -> bytes:
    """keccak256("<METHOD> <canonical url>"): binds a payment to one resource."""
    return keccak(text=f"{method.upper()} {canonical_url(url)}")


@dataclass
class MandateConfig:
    token: str
    per_tx_cap: int
    total_cap: int
    valid_until: int
    allowed_recipients: list[str]
    max_payments_per_window: int = 0
    window_seconds: int = 0


@dataclass
class MandateStatus:
    session_key: str
    token: str
    per_tx_cap: int
    total_cap: int
    spent: int
    valid_until: int
    revoked: bool
    exists: bool
    max_payments_per_window: int
    window_seconds: int
    allowed_recipients: list[str] = field(default_factory=list)
    chain_time: int = 0

    @property
    def remaining(self) -> int:
        return self.total_cap - self.spent

    @property
    def active(self) -> bool:
        return self.exists and not self.revoked and self.chain_time <= self.valid_until


@dataclass
class Payment:
    wallet: str
    token: str
    recipient: str
    amount: int
    resourceHash: bytes
    nonce: int
    validBefore: int

    def as_tuple(self) -> tuple:
        return (self.wallet, self.token, self.recipient, self.amount, self.resourceHash, self.nonce, self.validBefore)

    def to_json(self) -> dict:
        d = asdict(self)
        d["resourceHash"] = "0x" + self.resourceHash.hex()
        d["amount"], d["nonce"], d["validBefore"] = str(self.amount), str(self.nonce), str(self.validBefore)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Payment":
        return cls(
            wallet=d["wallet"], token=d["token"], recipient=d["recipient"], amount=int(d["amount"]),
            resourceHash=bytes.fromhex(d["resourceHash"].removeprefix("0x")),
            nonce=int(d["nonce"]), validBefore=int(d["validBefore"]),
        )


def payment_domain(chain_id: int, account_address: str) -> dict:
    return {"name": "MandateAccount", "version": "1", "chainId": chain_id, "verifyingContract": account_address}


def _signable(payment: Payment, chain_id: int):
    return encode_typed_data(
        domain_data=payment_domain(chain_id, payment.wallet),
        message_types=PAYMENT_TYPES,
        message_data={**asdict(payment)},
    )


def sign_payment(payment: Payment, chain_id: int, session_key) -> bytes:
    return bytes(session_key.sign_message(_signable(payment, chain_id)).signature)


def recover_payment_signer(payment: Payment, chain_id: int, signature: bytes) -> str:
    return Account.recover_message(_signable(payment, chain_id), signature=signature)
