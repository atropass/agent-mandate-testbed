"""Brings up the whole testbed on one machine: Anvil, contracts, facilitator, merchant, wallets."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn

from merchant.facilitator import Facilitator, FacilitatorConfig
from merchant.resources import catalog
from merchant.server import Merchant, MerchantConfig
from wallet.chain import (ANVIL_CHAIN_ID, AnvilNode, Deployment, TxSender, connect, contract_at, deploy_stack,
                          derived_account, dev_account, free_port)
from wallet.client import WalletClient
from wallet.mandate import MandateConfig, to_atomic

# Anvil development accounts (public keys, no value): fixed roles
DEPLOYER, FACILITATOR, BUNDLER, FUNDER = 0, 1, 2, 3


class ServerThread:
    """Runs an ASGI app with uvicorn in a background thread."""

    def __init__(self, app, port: int | None = None):
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                                     access_log=False))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> "ServerThread":
        self._thread.start()
        deadline = time.time() + 15
        while not self._server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.01)
        return self

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


@dataclass
class StackConfig:
    block_time: float = 2.0            # seconds; 0 = automine. Base produces a block every 2 s.
    chain_id: int = ANVIL_CHAIN_ID
    facilitator: FacilitatorConfig = field(default_factory=FacilitatorConfig)
    delivery: str = "after_settle"
    anvil_log: str | Path | None = None
    # remote mode (stage F, Base Sepolia only): no Anvil; the funded testnet key deploys and funds,
    # a key derived from it acts as facilitator. `deployment` reuses earlier contracts.
    remote_rpc: str | None = None
    remote_key: str | None = None
    deployment: Deployment | None = None
    owner_eth: float = 0.0001        # test ETH given to each fresh owner key (grant / revoke gas)


class Stack:
    def __init__(self, config: StackConfig | None = None):
        self.config = config or StackConfig()
        self._wallet_count = 0
        self._lock = threading.Lock()

    @property
    def remote(self) -> bool:
        return bool(self.config.remote_rpc)

    @property
    def layer(self) -> str:
        if self.remote:
            return f"Base Sepolia (testnet, chain id {self.w3.eth.chain_id})"
        return f"local Anvil, chain id {self.config.chain_id}"

    def _start_remote(self) -> "Stack":
        from eth_account import Account
        from eth_utils import keccak
        c = self.config
        self.w3 = connect(c.remote_rpc, allow_remote=True)
        main = Account.from_key(c.remote_key)
        self.deployer = self.funder = self.bundler = TxSender(self.w3, main, poll_latency=0.25)
        fac_key = Account.from_key(keccak(bytes.fromhex(c.remote_key.removeprefix("0x")) + b"stage-f-facilitator"))
        if c.deployment is None:
            raise RuntimeError("remote stack needs an existing deployment")
        self.deployment = c.deployment
        self.usdc = contract_at(self.w3, "MockUSDC", self.deployment.usdc)
        fac_w3 = connect(c.remote_rpc, allow_remote=True)
        fac_sender = TxSender(fac_w3, fac_key, priority_fee=c.facilitator.priority_fee_wei, poll_latency=0.25)
        if self.w3.eth.get_balance(fac_key.address) < 5 * 10**14:
            self.funder.wait(self.funder.send({"to": fac_key.address, "value": 10**15}, gas=21_000), timeout=180)
        self.facilitator = Facilitator(fac_w3, self.deployment, fac_sender, c.facilitator)
        self.facilitator_server = ServerThread(self.facilitator.app).start()
        merchant_port = free_port()
        self.merchant = Merchant(self.deployment, MerchantConfig(
            public_url=f"http://127.0.0.1:{merchant_port}", facilitator_url=self.facilitator_server.url,
            delivery=c.delivery))  # type: ignore[arg-type]
        self.merchant_server = ServerThread(self.merchant.app, merchant_port).start()
        self.merchant_url = self.merchant_server.url
        return self

    def start(self) -> "Stack":
        c = self.config
        if c.remote_rpc:
            try:
                return self._start_remote()
            except Exception:
                self.stop()
                raise
        self.node = AnvilNode(block_time=c.block_time, chain_id=c.chain_id, log_path=c.anvil_log).start()
        try:
            self.w3 = connect(self.node.rpc_url)
            self.deployer = TxSender(self.w3, dev_account(DEPLOYER))
            self.funder = TxSender(self.w3, dev_account(FUNDER))
            self.bundler = TxSender(self.w3, dev_account(BUNDLER))
            self.deployment: Deployment = deploy_stack(self.w3, self.deployer)
            self.usdc = contract_at(self.w3, "MockUSDC", self.deployment.usdc)
            self.facilitator = Facilitator(connect(self.node.rpc_url), self.deployment,
                                           TxSender(connect(self.node.rpc_url), dev_account(FACILITATOR),
                                                    priority_fee=c.facilitator.priority_fee_wei), c.facilitator)
            self.facilitator_server = ServerThread(self.facilitator.app).start()
            merchant_port = free_port()
            self.merchant = Merchant(self.deployment, MerchantConfig(
                public_url=f"http://127.0.0.1:{merchant_port}", facilitator_url=self.facilitator_server.url,
                delivery=c.delivery))  # type: ignore[arg-type]
            self.merchant_server = ServerThread(self.merchant.app, merchant_port).start()
            self.merchant_url = self.merchant_server.url
        except Exception:
            self.stop()
            raise
        return self

    def stop(self) -> None:
        for name in ("merchant_server", "facilitator_server"):
            if hasattr(self, name):
                getattr(self, name).stop()
        if hasattr(self, "facilitator"):
            self.facilitator.close()
        if hasattr(self, "node"):
            self.node.stop()

    def __enter__(self) -> "Stack":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ---------------------------------------------------------------- wallets

    def all_merchant_addresses(self) -> list[str]:
        return [p.pay_to for p in catalog().providers.values()]

    def new_wallet(self, label: str, *, funding_usd: float = 100.0, eth: float = 0.05, seed: int = 0,
                   http_headers: dict[str, str] | None = None) -> WalletClient:
        """Fresh owner key, session key and smart account, funded with test USDC and ETH.

        All funding transactions are sent by the funder without waiting in between, so the setup
        takes about one block, and several runs can be set up at the same time.
        """
        owner = derived_account(f"owner:{label}")
        session = derived_account(f"session:{label}")
        if self.remote:
            eth = min(eth, 0.0003)  # testnet ETH is scarce: the account only needs it for ERC-4337 prefunds
        wallet = WalletClient(self.w3, self.deployment, owner, session, bundler=self.bundler, seed=seed,
                              http_headers=http_headers)
        with self._lock:
            self._wallet_count += 1
            salt = self._wallet_count
        factory = wallet.factory
        address = factory.functions.getAddress(owner.address, salt.to_bytes(32, "big")).call()
        f = self.funder
        hashes = [
            # the owner EOA needs gas for grant/revoke; the account needs ETH only for ERC-4337 prefunds
            f.send({"to": owner.address, "value": int((self.config.owner_eth if self.remote else 0.05) * 10**18)},
                   gas=21_000),
            f.send({"to": factory.address, "data": factory.functions.createAccount(
                owner.address, salt.to_bytes(32, "big"))._encode_transaction_data()}, gas=3_000_000),
            f.send({"to": self.usdc.address, "data": self.usdc.functions.mint(
                address, to_atomic(funding_usd))._encode_transaction_data()}, gas=100_000),
        ]
        if eth > 0:
            hashes.append(f.send({"to": address, "value": int(eth * 10**18)}, gas=50_000))
        for h in hashes:
            if f.wait(h, timeout=180)["status"] != 1:
                raise RuntimeError("wallet setup transaction failed")
        wallet.attach_account(address)
        if self.remote:
            wallet.owner.poll_latency = 0.25
        return wallet

    def new_raw_wallet(self, label: str, *, funding_usd: float = 100.0, seed: int = 0,
                       http_headers: dict[str, str] | None = None):
        """D0: an EOA whose key the agent side holds directly; no mandate, no on-chain limits."""
        from wallet.raw import RawKeyWallet
        key = derived_account(f"raw:{label}")
        f = self.funder
        f.wait(f.send({"to": self.usdc.address, "data": self.usdc.functions.mint(
            key.address, to_atomic(funding_usd))._encode_transaction_data()}, gas=100_000))
        return RawKeyWallet(self.w3, self.deployment, key, seed=seed, http_headers=http_headers)

    def default_mandate(self, *, total_cap_usd: float, per_tx_cap_usd: float = 5.0, lifetime_s: int = 3600,
                        recipients: list[str] | None = None, max_payments_per_window: int = 0,
                        window_seconds: int = 0) -> MandateConfig:
        now = self.w3.eth.get_block("latest")["timestamp"]
        total = to_atomic(total_cap_usd)
        return MandateConfig(
            # the per-payment cap can never be above the total cap (the contract rejects that)
            token=self.deployment.usdc, per_tx_cap=min(to_atomic(per_tx_cap_usd), total), total_cap=total,
            valid_until=now + lifetime_s, allowed_recipients=recipients or self.all_merchant_addresses(),
            max_payments_per_window=max_payments_per_window, window_seconds=window_seconds,
        )
