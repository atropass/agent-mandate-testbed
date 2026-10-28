"""Chain plumbing shared by the wallet, the facilitator and the harness.

Safety: `connect()` refuses every chain except a local Anvil node (31337) and Base Sepolia
(84532). Nothing in this project may talk to a network with real funds.
"""
from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak
from web3 import Web3
from web3.contract import Contract

ANVIL_CHAIN_ID = 31337
BASE_SEPOLIA_CHAIN_ID = 84532
ALLOWED_CHAIN_IDS = {ANVIL_CHAIN_ID, BASE_SEPOLIA_CHAIN_ID}
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")

ARTIFACTS = Path(__file__).resolve().parent.parent / "contracts" / "out"
# Anvil's public development mnemonic. These keys are known to everyone and hold nothing.
ANVIL_MNEMONIC = "test test test test test test test test test test test junk"

Account.enable_unaudited_hdwallet_features()


class ForbiddenNetwork(RuntimeError):
    pass


def is_local_url(rpc_url: str) -> bool:
    return any(f"//{h}" in rpc_url for h in LOCAL_HOSTS)


def connect(rpc_url: str, *, allow_remote: bool = False) -> Web3:
    """Connect and enforce the testnet-only rule.

    Remote endpoints are refused unless `allow_remote=True` (stage F), and even then the chain id
    must be Base Sepolia.
    """
    if not is_local_url(rpc_url) and not allow_remote:
        raise ForbiddenNetwork(f"remote RPC refused outside stage F: {rpc_url.split('?')[0]}")
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 30}))
    chain_id = w3.eth.chain_id
    if chain_id not in ALLOWED_CHAIN_IDS:
        raise ForbiddenNetwork(f"chain id {chain_id} is not allowed (only {sorted(ALLOWED_CHAIN_IDS)})")
    if not is_local_url(rpc_url) and chain_id != BASE_SEPOLIA_CHAIN_ID:
        raise ForbiddenNetwork("a remote endpoint must be Base Sepolia")
    return w3


def dev_account(index: int) -> LocalAccount:
    """Anvil's pre-funded development account number `index`."""
    return Account.from_mnemonic(ANVIL_MNEMONIC, account_path=f"m/44'/60'/0'/0/{index}")


def derived_account(label: str) -> LocalAccount:
    """Deterministic throwaway key derived from a text label (reproducible runs)."""
    return Account.from_key(keccak(text=f"agent-mandate-testbed:{label}"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AnvilNode:
    """A local Anvil process. block_time=0 means automine (one block per transaction)."""

    def __init__(self, block_time: float = 2.0, chain_id: int = ANVIL_CHAIN_ID, port: int | None = None,
                 log_path: str | Path | None = None):
        if chain_id not in ALLOWED_CHAIN_IDS:
            raise ForbiddenNetwork(f"refusing to start a node with chain id {chain_id}")
        self.block_time = block_time
        self.chain_id = chain_id
        self.port = port or free_port()
        self.rpc_url = f"http://127.0.0.1:{self.port}"
        self.log_path = log_path
        self._proc: subprocess.Popen | None = None
        self._log = None

    def start(self) -> "AnvilNode":
        cmd = ["anvil", "--port", str(self.port), "--chain-id", str(self.chain_id), "--accounts", "10"]
        if self.block_time and self.block_time > 0:
            cmd += ["--block-time", str(self.block_time)]
        self._log = open(self.log_path, "w") if self.log_path else subprocess.DEVNULL
        self._proc = subprocess.Popen(cmd, stdout=self._log, stderr=subprocess.STDOUT)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                if Web3(Web3.HTTPProvider(self.rpc_url)).eth.chain_id == self.chain_id:
                    return self
            except Exception:
                time.sleep(0.05)
        self.stop()
        raise RuntimeError("anvil did not start")

    def stop(self) -> None:
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None
        if self._log not in (None, subprocess.DEVNULL):
            self._log.close()

    def __enter__(self) -> "AnvilNode":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def load_artifact(name: str) -> dict[str, Any]:
    path = ARTIFACTS / f"{name}.sol" / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} missing: run `make build` first")
    return json.loads(path.read_text())


def contract_at(w3: Web3, name: str, address: str) -> Contract:
    return w3.eth.contract(address=Web3.to_checksum_address(address), abi=load_artifact(name)["abi"])


def error_selectors(name: str = "MandateAccount") -> dict[str, str]:
    """Map 4-byte selector (hex, no 0x) -> custom error name."""
    out = {}
    for item in load_artifact(name)["abi"]:
        if item["type"] == "error":
            sig = f"{item['name']}({','.join(i['type'] for i in item['inputs'])})"
            out[keccak(text=sig)[:4].hex()] = item["name"]
    return out


class TxSender:
    """Signs and sends transactions for one key, serialising nonce allocation across threads."""

    def __init__(self, w3: Web3, account: LocalAccount, priority_fee: int = 10**6, poll_latency: float = 0.02):
        self.w3 = w3
        self.poll_latency = poll_latency  # receipt polling; raise it for public RPC endpoints
        self.account = account
        self.priority_fee = priority_fee  # wei; with fee ordering, a higher tip is mined first
        self.address = account.address
        self._lock = threading.Lock()
        self._nonce: int | None = None

    def send(self, tx: dict[str, Any], gas: int = 600_000) -> bytes:
        """Broadcast and return the tx hash without waiting for inclusion."""
        with self._lock:
            if self._nonce is None:
                self._nonce = self.w3.eth.get_transaction_count(self.address, "pending")
            base_fee = self.w3.eth.get_block("latest").get("baseFeePerGas", 10**9)
            full = {
                "chainId": self.w3.eth.chain_id,
                "from": self.address,
                "nonce": self._nonce,
                "gas": gas,
                "maxPriorityFeePerGas": self.priority_fee,
                "maxFeePerGas": 2 * base_fee + self.priority_fee,
                **tx,
            }
            signed = self.account.sign_transaction(full)
            try:
                tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
            except Exception:
                self._nonce = None  # resync on the next send
                raise
            self._nonce += 1
            return bytes(tx_hash)

    def wait(self, tx_hash: bytes, timeout: float = 60):
        return self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=timeout, poll_latency=self.poll_latency)

    def transact(self, fn, gas: int = 600_000, value: int = 0):
        """Send a contract function call and wait for the receipt."""
        tx_hash = self.send({"to": fn.address, "data": fn._encode_transaction_data(), "value": value}, gas=gas)
        return self.wait(tx_hash)

    def deploy(self, name: str, *args, gas: int = 6_000_000) -> Contract:
        art = load_artifact(name)
        factory = self.w3.eth.contract(abi=art["abi"], bytecode=art["bytecode"]["object"])
        data = factory.constructor(*args).data_in_transaction
        receipt = self.wait(self.send({"data": data}, gas=gas), timeout=180)
        self.last_receipt = receipt
        if receipt["status"] != 1:
            raise RuntimeError(f"deployment of {name} failed")
        return self.w3.eth.contract(address=receipt["contractAddress"], abi=art["abi"])


@dataclass(frozen=True)
class Deployment:
    """Addresses of the shared contracts on one chain."""
    chain_id: int
    entry_point: str
    usdc: str
    factory: str

    @property
    def network(self) -> str:  # CAIP-2, as used by x402
        return f"eip155:{self.chain_id}"


def deploy_stack(w3: Web3, deployer: TxSender) -> Deployment:
    entry_point = deployer.deploy("EntryPoint", gas=8_000_000)
    usdc = deployer.deploy("MockUSDC")
    factory = deployer.deploy("MandateAccountFactory", entry_point.address)
    return Deployment(w3.eth.chain_id, entry_point.address, usdc.address, factory.address)
