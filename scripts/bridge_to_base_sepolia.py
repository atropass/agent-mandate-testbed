"""Bridge test ETH from Ethereum Sepolia to Base Sepolia for the throwaway testbed key.

    uv run python scripts/bridge_to_base_sepolia.py [--amount 0.015]

Testnet only: refuses to run unless the L1 RPC reports chain id 11155111 (Ethereum Sepolia) and the
L2 RPC reports 84532 (Base Sepolia). Uses the official Base Sepolia L1StandardBridge proxy on
Ethereum Sepolia, address taken from https://docs.base.org/base-chain/network-information/base-contracts
(checked 2026-11-04; the same page lists 0x3154... as the mainnet bridge, which is never used here).
The key is read from .env (TESTNET_PRIVATE_KEY) and never printed. Writes
results/raw/stage_f/bridge.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import rlp
from eth_account import Account
from eth_utils import keccak, to_bytes
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.secrets import env_setting, get_key  # noqa: E402

SEPOLIA_CHAIN_ID = 11155111
BASE_SEPOLIA_CHAIN_ID = 84532
L1_STANDARD_BRIDGE = "0xfd0Bf71F60660E2f608ed56e1659C450eB113120"   # Base Sepolia L1StandardBridge (proxy)
OPTIMISM_PORTAL = "0x49f53e41452C74589E85cA1677426Ba426459e85"      # Base Sepolia OptimismPortal (proxy)
MIN_GAS_LIMIT = 200_000
BRIDGE_ABI = [{"type": "function", "name": "depositETH", "stateMutability": "payable",
               "inputs": [{"name": "_minGasLimit", "type": "uint32"}, {"name": "_extraData", "type": "bytes"}],
               "outputs": []}]
DEPOSITED_TOPIC = keccak(text="TransactionDeposited(address,address,uint256,bytes)")
OUT = ROOT / "results" / "raw" / "stage_f" / "bridge.json"


def connect(url: str, chain_id: int) -> Web3:
    w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 30}))
    got = w3.eth.chain_id
    if got != chain_id:
        raise SystemExit(f"refusing: {url.split('?')[0]} reports chain id {got}, expected {chain_id}")
    return w3


def l2_deposit_hash(receipt) -> str | None:
    """OP-stack deposit tx hash from the portal's TransactionDeposited log (user deposit, domain 0)."""
    for log in receipt["logs"]:
        if log["address"].lower() == OPTIMISM_PORTAL.lower() and bytes(log["topics"][0]) == DEPOSITED_TOPIC:
            frm = "0x" + bytes(log["topics"][1])[-20:].hex()
            to = "0x" + bytes(log["topics"][2])[-20:].hex()
            raw = bytes(log["data"])
            opaque = raw[64:64 + int.from_bytes(raw[32:64], "big")]  # abi-encoded `bytes opaqueData`
            mint, value = int.from_bytes(opaque[0:32], "big"), int.from_bytes(opaque[32:64], "big")
            gas, is_creation, data = int.from_bytes(opaque[64:72], "big"), opaque[72], opaque[73:]
            source = keccak(b"\x00" * 32 + keccak(bytes(receipt["blockHash"]) + log["logIndex"].to_bytes(32, "big")))
            tx = [source, to_bytes(hexstr=frm), b"" if is_creation else to_bytes(hexstr=to), mint, value, gas, False, data]
            return "0x" + keccak(b"\x7e" + rlp.encode(tx)).hex()
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--amount", type=float, default=0.015)
    ap.add_argument("--all", action="store_true", help="bridge the whole balance minus this transaction's fee")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    l1 = connect(env_setting("SEPOLIA_RPC_URL") or "https://ethereum-sepolia-rpc.publicnode.com", SEPOLIA_CHAIN_ID)
    l2 = connect(env_setting("BASE_SEPOLIA_RPC_URL") or "https://sepolia.base.org", BASE_SEPOLIA_CHAIN_ID)
    acct = Account.from_key(get_key("TESTNET_PRIVATE_KEY"))
    if len(l1.eth.get_code(L1_STANDARD_BRIDGE)) == 0:
        raise SystemExit("refusing: no contract at the documented L1StandardBridge address")
    amount = Web3.to_wei(args.amount, "ether")
    l1_before, l2_before = l1.eth.get_balance(acct.address), l2.eth.get_balance(acct.address)
    print(f"{acct.address}: Sepolia {l1_before / 1e18:.6f} ETH, Base Sepolia {l2_before / 1e18:.6f} ETH")

    bridge = l1.eth.contract(address=L1_STANDARD_BRIDGE, abi=BRIDGE_ABI)
    fn = bridge.functions.depositETH(MIN_GAS_LIMIT, b"")
    base = l1.eth.get_block("latest")["baseFeePerGas"]
    tip = l1.eth.max_priority_fee
    if args.all:
        probe = l1_before // 2
        gas = int(fn.estimate_gas({"from": acct.address, "value": probe}) * 1.3)
        reserve = 2 * gas * (2 * base + tip)  # twice the worst-case fee of this one transaction
        amount = l1_before - reserve
        args.amount = amount / 1e18
        print(f"bridging all but {reserve} wei reserved for this transaction's gas")
    gas = int(fn.estimate_gas({"from": acct.address, "value": amount}) * 1.3)
    tx = fn.build_transaction({"from": acct.address, "value": amount, "gas": gas, "nonce": l1.eth.get_transaction_count(acct.address),
                               "maxPriorityFeePerGas": tip, "maxFeePerGas": 2 * base + tip, "chainId": SEPOLIA_CHAIN_ID})
    if l1_before < amount + gas * tx["maxFeePerGas"]:
        raise SystemExit("refusing: not enough Sepolia ETH for the amount plus gas")
    t0 = time.time()
    h = l1.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    print("L1 tx sent:", "0x" + bytes(h).hex())
    r1 = l1.eth.wait_for_transaction_receipt(h, timeout=600, poll_latency=3)
    t1 = time.time()
    if r1["status"] != 1:
        raise SystemExit("L1 deposit transaction reverted")
    l2_hash = l2_deposit_hash(r1)
    print(f"L1 tx mined in block {r1['blockNumber']} after {t1 - t0:.0f} s; expected L2 deposit tx {l2_hash}")

    deadline = time.time() + 1800
    while time.time() < deadline:
        if l2.eth.get_balance(acct.address) > l2_before:
            break
        time.sleep(10)
    t2 = time.time()
    l2_tx = None
    if l2_hash:
        try:
            l2_tx = l2.eth.get_transaction_receipt(l2_hash)
        except Exception:
            l2_tx = None
    l1_after, l2_after = l1.eth.get_balance(acct.address), l2.eth.get_balance(acct.address)
    res = {
        "address": acct.address, "amount_eth": args.amount, "amount_wei": amount, "l1_bridge": L1_STANDARD_BRIDGE,
        "l1_tx": "0x" + bytes(h).hex(), "l1_block": r1["blockNumber"], "l1_gas_used": r1["gasUsed"],
        "l1_effective_gas_price_wei": r1.get("effectiveGasPrice"),
        "l2_deposit_tx": l2_hash, "l2_deposit_found": l2_tx is not None,
        "l2_block": l2_tx["blockNumber"] if l2_tx else None,
        "l1_confirm_s": t1 - t0, "credited_after_s": t2 - t0, "credited": l2_after > l2_before,
        "sepolia_before_eth": l1_before / 1e18, "sepolia_after_eth": l1_after / 1e18,
        "base_sepolia_before_eth": l2_before / 1e18, "base_sepolia_after_eth": l2_after / 1e18,
        "layer": "Ethereum Sepolia (11155111) -> Base Sepolia (84532), testnets only",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(res, indent=1, default=str))
    return 0 if res["credited"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
