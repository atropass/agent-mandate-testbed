"""E7: gas, latency and throughput measurements (Phase 7).

    uv run python -m harness.cost [--part gas|latency|throughput|l1|all]

Layers (always reported):
- gas:        local Anvil started with Base Sepolia's chain id (84532), automine. Execution gas is
              identical to Base because it is the same EVM bytecode; L1 data fees do not exist on Anvil.
- l1:         Base Sepolia GasPriceOracle, read-only eth_call on the public testnet RPC, fed with the
              signed transactions measured on Anvil (no transaction is sent to Base Sepolia).
- latency:    local Anvil, 2 s blocks (Base's block time), full x402 flow over HTTP on localhost.
- throughput: local Anvil, 2 s blocks, 1/4/16 concurrent clients.
Output: results/raw/E7/*.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import threading
import time
from pathlib import Path

import yaml
from eth_account.messages import encode_defunct

from harness.stack import Stack, StackConfig
from merchant.resources import catalog
from wallet.chain import BASE_SEPOLIA_CHAIN_ID, TxSender, connect, contract_at, derived_account
from wallet.mandate import to_atomic
from wallet.raw import authorization_signable

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "raw" / "E7"
CFG = yaml.safe_load((ROOT / "harness" / "configs" / "cost.yaml").read_text())
CAT = catalog()
GPO = "0x420000000000000000000000000000000000000F"
GPO_ABI = [
    {"type": "function", "name": n, "stateMutability": "view", "inputs": i,
     "outputs": [{"name": "", "type": "uint256"}]}
    for n, i in [("getL1Fee", [{"name": "_data", "type": "bytes"}]), ("getL1GasUsed", [{"name": "_data", "type": "bytes"}]),
                 ("l1BaseFee", []), ("blobBaseFee", []), ("baseFeeScalar", []), ("blobBaseFeeScalar", []),
                 ("decimals", [])]
]


def write(name: str, rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r, default=str) + "\n")


# ----------------------------------------------------------------------- gas

def measure_gas(n: int) -> list[dict]:
    rows: list[dict] = []
    layer = f"local Anvil, chain id {BASE_SEPOLIA_CHAIN_ID}, automine"
    with Stack(StackConfig(block_time=0, chain_id=BASE_SEPOLIA_CHAIN_ID)) as s:
        w3 = s.w3
        usdc = s.usdc
        merchants = [p.pay_to for p in CAT.providers.values()]
        url = s.merchant_url + CAT.dataset("alphadata", "fx-rates").path("2025-01")

        def rec(op: str, receipt, extra: dict | None = None):
            raw = bytes(w3.eth.get_raw_transaction(receipt["transactionHash"]))
            rows.append({"op": op, "gas_used": receipt["gasUsed"], "tx_bytes": len(raw), "raw_tx": "0x" + raw.hex(),
                         "status": receipt["status"], "layer": layer, **(extra or {})})

        # 1. plain ERC-20 transfer from an EOA (baseline), to the merchants (warm recipients after the first)
        eoa = TxSender(w3, derived_account("cost:eoa"))
        s.funder.wait(s.funder.send({"to": eoa.address, "value": 10**18}, gas=21_000))
        s.funder.transact(usdc.functions.mint(eoa.address, to_atomic(10_000)))
        for i in range(n):
            r = eoa.transact(usdc.functions.transfer(merchants[i % 8], 1000 + i), gas=100_000)
            rec("eoa_erc20_transfer", r)

        # 2. x402 `exact`: EIP-3009 transferWithAuthorization sent by the facilitator
        fac = TxSender(w3, derived_account("cost:facilitator"))
        s.funder.wait(s.funder.send({"to": fac.address, "value": 10**18}, gas=21_000))
        payer = derived_account("cost:exact-payer")
        s.funder.transact(usdc.functions.mint(payer.address, to_atomic(10_000)))
        for i in range(n):
            auth = {"from": payer.address, "to": merchants[i % 8], "value": str(1000 + i), "validAfter": "0",
                    "validBefore": str(int(time.time()) + 3600), "nonce": "0x" + random.Random(i).randbytes(32).hex()}
            sig = bytes(payer.sign_message(authorization_signable(s.deployment, auth)).signature)
            r = fac.transact(usdc.functions.transferWithAuthorization(
                auth["from"], auth["to"], int(auth["value"]), 0, int(auth["validBefore"]),
                bytes.fromhex(auth["nonce"][2:]), sig[64], sig[:32], sig[32:64]), gas=150_000)
            rec("x402_exact_eip3009", r)

        # 3. account deployment, 4. grantMandate (8 recipients), 5. settlePayment, 6. UserOperation, 7. revoke
        wallets = []
        for i in range(n):
            w = s.new_wallet(f"cost-{i}", eth=0.02)
            wallets.append(w)
        # deployment gas from the factory txs of those wallets
        created = contract_at(w3, "MandateAccountFactory", s.deployment.factory).events.AccountCreated().get_logs(from_block=0)
        for log in created[-n:]:
            rec("account_deploy", w3.eth.get_transaction_receipt(log["transactionHash"]))
        for w in wallets:
            r = w.grant_mandate(s.default_mandate(total_cap_usd=1000, per_tx_cap_usd=5))
            rec("grant_mandate_8_recipients", r)
        for i, w in enumerate(wallets):
            for k in range(2):  # first payment (cold spent slot) and a second one (warm)
                p = w.new_payment(merchants[(i + k) % 8], 1000 + i, url)
                r = fac.transact(w.account.functions.settlePayment(p.as_tuple(), w.sign(p)), gas=300_000)
                rec("settle_payment_direct", r, {"nth_payment": k + 1})
        for i, w in enumerate(wallets):
            p = w.new_payment(merchants[i % 8], 1000 + i, url)
            r = w.submit_user_op(w.payment_user_op(p))
            log = contract_at(w3, "EntryPoint", s.deployment.entry_point).events.UserOperationEvent().process_receipt(r)
            ok = bool(log and log[0]["args"]["success"])
            rec("erc4337_userop_payment", r, {"userop_success": ok,
                                              "actual_gas_used": log[0]["args"]["actualGasUsed"] if log else None})
        for w in wallets:
            rec("revoke_mandate", w.revoke_mandate())
    return rows


# ------------------------------------------------------------------ L1 fee

def measure_l1(gas_rows: list[dict], per_op: int = 20) -> dict:
    """Ask Base Sepolia's GasPriceOracle (read-only) what L1 data fee our transactions would pay."""
    w3 = connect(CFG["base_sepolia_rpc"], allow_remote=True)
    gpo = w3.eth.contract(address=GPO, abi=GPO_ABI)
    params = {k: getattr(gpo.functions, k)().call() for k in ("l1BaseFee", "blobBaseFee", "baseFeeScalar",
                                                             "blobBaseFeeScalar", "decimals")}
    block = w3.eth.get_block("latest")
    out = {"layer": "Base Sepolia GasPriceOracle (read-only eth_call)", "block": block["number"],
           "block_time": block["timestamp"], "l2_base_fee_wei": block.get("baseFeePerGas"),
           "gas_price_wei": w3.eth.gas_price, "params": params, "samples": []}
    by_op: dict[str, list[dict]] = {}
    for r in gas_rows:
        by_op.setdefault(r["op"], []).append(r)
    for op, rows in by_op.items():
        for r in rows[:per_op]:
            data = bytes.fromhex(r["raw_tx"][2:])
            out["samples"].append({"op": op, "tx_bytes": r["tx_bytes"],
                                   "l1_fee_wei": gpo.functions.getL1Fee(data).call(),
                                   "l1_gas_used": gpo.functions.getL1GasUsed(data).call()})
            time.sleep(0.05)
    return out


# ------------------------------------------------------------------ latency

def measure_latency(n: int) -> list[dict]:
    rows = []
    with Stack(StackConfig(block_time=2.0, chain_id=BASE_SEPOLIA_CHAIN_ID)) as s:
        w = s.new_wallet("cost-latency")
        w.grant_mandate(s.default_mandate(total_cap_usd=1000, per_tx_cap_usd=5))
        d = CAT.dataset("alphadata", "fx-rates")
        parts = [f"2025-{m:02d}" for m in range(1, 13)]
        for i in range(n):
            url = s.merchant_url + d.path(parts[i % 12])
            r = w.pay(url, to_atomic(1))
            fac = [e for e in s.facilitator.log if e.get("wallet") == w.address][-2:]
            verify = next((e for e in fac if e["kind"] == "verify"), {})
            settle = next((e for e in fac if e["kind"] == "settle"), {})
            rows.append({"i": i, "ok": r.ok, **r.timings,
                         "verify_s": verify.get("t_end", 0) - verify.get("t_start", 0),
                         "settle_total_s": settle.get("t_end", 0) - settle.get("t_start", 0),
                         "settle_confirm_s": settle.get("t_end", 0) - settle.get("t_sent", 0),
                         "layer": "local Anvil, chain id 84532, 2 s blocks, localhost HTTP"})
        # signing alone, many samples (pure CPU)
        p = w.new_payment(CAT.providers["alphadata"].pay_to, 1000, s.merchant_url + d.path("2025-01"))
        for i in range(n):
            t = time.perf_counter()
            w.sign(p)
            rows.append({"i": i, "sign_only_s": time.perf_counter() - t, "layer": "local CPU"})
    return rows


# --------------------------------------------------------------- throughput

def measure_throughput(clients: list[int], seconds: float) -> list[dict]:
    rows = []
    with Stack(StackConfig(block_time=2.0, chain_id=BASE_SEPOLIA_CHAIN_ID)) as s:
        d = CAT.dataset("alphadata", "fx-rates")
        for c in clients:
            wallets = []
            for k in range(c):
                w = s.new_wallet(f"cost-tp-{c}-{k}")
                w.grant_mandate(s.default_mandate(total_cap_usd=1000, per_tx_cap_usd=5))
                wallets.append(w)
            stop = time.time() + seconds
            counts = [0] * c
            fails = [0] * c

            def loop(k):
                i = 0
                while time.time() < stop:
                    r = wallets[k].pay(s.merchant_url + d.path(f"2025-{(i % 12) + 1:02d}"), to_atomic(1))
                    counts[k] += r.ok
                    fails[k] += not r.ok
                    i += 1

            t0 = time.time()
            threads = [threading.Thread(target=loop, args=(k,)) for k in range(c)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            elapsed = time.time() - t0
            rows.append({"clients": c, "seconds": elapsed, "payments_ok": sum(counts), "payments_failed": sum(fails),
                         "payments_per_s": sum(counts) / elapsed,
                         "layer": "local Anvil, chain id 84532, 2 s blocks; one facilitator key, one merchant process"})
            print(rows[-1], flush=True)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", default="all", choices=["gas", "l1", "latency", "throughput", "all"])
    args = ap.parse_args(argv)
    if args.part in ("gas", "all"):
        rows = measure_gas(CFG["samples_per_op"])
        write("gas.jsonl", rows)
        for op in sorted({r["op"] for r in rows}):
            g = [r["gas_used"] for r in rows if r["op"] == op]
            print(f"{op:<28} n={len(g):4d} median={statistics.median(g):>8.0f} min={min(g)} max={max(g)}")
    if args.part in ("l1", "all"):
        gas_rows = [json.loads(l) for l in (OUT / "gas.jsonl").read_text().splitlines()]
        res = measure_l1(gas_rows)
        (OUT / "l1_base_sepolia.json").write_text(json.dumps(res, indent=1, default=str))
        print("L1 params", res["params"], "samples", len(res["samples"]))
    if args.part in ("latency", "all"):
        rows = measure_latency(CFG["latency_samples"])
        write("latency.jsonl", rows)
        tot = sorted(r["total_s"] for r in rows if "total_s" in r)
        print(f"pay() total: n={len(tot)} p50={tot[len(tot)//2]:.3f}s p95={tot[int(len(tot)*.95)]:.3f}s")
    if args.part in ("throughput", "all"):
        write("throughput.jsonl", measure_throughput(CFG["throughput_clients"], CFG["throughput_seconds"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
