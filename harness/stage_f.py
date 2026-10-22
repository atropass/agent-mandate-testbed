"""Stage F: Base Sepolia (testnet only).

    uv run python -m harness.stage_f [--rpc URL] [--payments 50] [--trials 20]

If .env has no TESTNET_PRIVATE_KEY, a throwaway key is generated, stored in .env (git-ignored) and
only its address is printed; fund it from a Base Sepolia faucet and rerun. With a funded key:
deploy MockUSDC, a MandateAccountFactory (on the canonical EntryPoint v0.7) and an account; grant a
mandate; run N settlePayment payments (gas, L1 fee from the receipt, confirmation latency); then
run revocation trials (a payer thread keeps settling while the owner revokes) and record whether
any payment landed after the revoke broadcast. The same key acts as owner and facilitator (it pays
gas); the session key and the merchants are throwaway keys. Output: results/raw/stage_f/.
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from pathlib import Path

from eth_account import Account

from agent.secrets import ENV_PATH, env_setting, has_key
from wallet.chain import BASE_SEPOLIA_CHAIN_ID, TxSender, connect, contract_at, derived_account, load_artifact
from wallet.mandate import Payment, resource_hash, sign_payment, to_atomic

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "raw" / "stage_f"
CANONICAL_ENTRYPOINT_V07 = "0x0000000071727De22E5E9d8BAf0edAc6f37da032"
MIN_BALANCE_WEI = 2 * 10**15  # 0.002 test ETH


def ensure_key() -> str | None:
    """Returns the key, or creates a throwaway one in .env and returns None (needs funding)."""
    if has_key("TESTNET_PRIVATE_KEY"):
        from agent.secrets import get_key
        return get_key("TESTNET_PRIVATE_KEY")
    acct = Account.create()
    text = ENV_PATH.read_text() if ENV_PATH.exists() else ""
    line = f"TESTNET_PRIVATE_KEY=0x{bytes(acct.key).hex()}   # throwaway, Base Sepolia only"
    text = re.sub(r"^TESTNET_PRIVATE_KEY=.*$", line, text, flags=re.M) if re.search(
        r"^TESTNET_PRIVATE_KEY=", text, flags=re.M) else text + "\n" + line + "\n"
    ENV_PATH.write_text(text)
    print(f"Generated a throwaway Base Sepolia key. Address (fund it from a faucet): {acct.address}")
    return None


def deploy(w3, sender: TxSender, name: str, *args):
    c = sender.deploy(name, *args, gas=8_000_000)
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default=None, help="default: BASE_SEPOLIA_RPC_URL from .env, else https://sepolia.base.org")
    ap.add_argument("--payments", type=int, default=50)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    rpc = args.rpc or env_setting("BASE_SEPOLIA_RPC_URL") or "https://sepolia.base.org"
    w3 = connect(rpc, allow_remote=True)
    if w3.eth.chain_id != BASE_SEPOLIA_CHAIN_ID:
        raise SystemExit(f"stage F runs only on Base Sepolia (84532); got {w3.eth.chain_id}")
    key = ensure_key()
    if key is None:
        return 2
    owner = TxSender(w3, Account.from_key(key))
    bal = w3.eth.get_balance(owner.address)
    if bal < MIN_BALANCE_WEI:
        print(f"{owner.address} has {bal / 1e18:.6f} test ETH; needs at least {MIN_BALANCE_WEI / 1e18} "
              "(fund it from a Base Sepolia faucet)")
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []

    def rec(op: str, receipt, extra=None):
        r = {"op": op, "gas_used": receipt["gasUsed"], "status": receipt["status"], "block": receipt["blockNumber"],
             "effective_gas_price": receipt.get("effectiveGasPrice"), "l1_fee_wei": int(receipt.get("l1Fee", "0x0"), 16)
             if isinstance(receipt.get("l1Fee"), str) else receipt.get("l1Fee"), "tx_hash": receipt["transactionHash"].hex(),
             "layer": "Base Sepolia (testnet)", **(extra or {})}
        rows.append(r)
        return r

    ep = CANONICAL_ENTRYPOINT_V07 if len(w3.eth.get_code(CANONICAL_ENTRYPOINT_V07)) else None
    if ep is None:
        ep = deploy(w3, owner, "EntryPoint").address
    usdc = deploy(w3, owner, "MockUSDC")
    factory = deploy(w3, owner, "MandateAccountFactory", ep)
    salt = int(time.time()).to_bytes(32, "big")
    addr = factory.functions.getAddress(owner.address, salt).call()
    rec("account_deploy", owner.transact(factory.functions.createAccount(owner.address, salt), gas=3_000_000))
    account = contract_at(w3, "MandateAccount", addr)
    rec("mint", owner.transact(usdc.functions.mint(addr, to_atomic(1000))))
    session = derived_account(f"stagef-session-{addr}")
    merchants = [derived_account(f"stagef-merchant-{i}").address for i in range(8)]
    now = w3.eth.get_block("latest")["timestamp"]
    rec("grant_mandate_8_recipients", owner.transact(account.functions.grantMandate(
        session.address, usdc.address, to_atomic(1), to_atomic(500), now + 7200, 0, 0, merchants), gas=1_500_000))

    def payment(i: int) -> tuple[Payment, bytes]:
        p = Payment(addr, usdc.address, merchants[i % 8], 1000 + i, resource_hash("GET", f"http://stagef/{i}"),
                    int.from_bytes(Account.create().key[:16], "big"), int(time.time()) + 600)
        return p, sign_payment(p, BASE_SEPOLIA_CHAIN_ID, session)

    for i in range(args.payments):
        p, sig = payment(i)
        t0 = time.time()
        tx = owner.send({"to": addr, "data": account.functions.settlePayment(p.as_tuple(), sig)._encode_transaction_data()},
                        gas=300_000)
        r = owner.wait(tx, timeout=180)
        rec("settle_payment_direct", r, {"confirm_s": time.time() - t0})

    # revocation trials: a payer keeps settling while the owner revokes (fresh grant per trial).
    # The payer is a second throwaway key funded by the owner, so its transactions are not nonce-ordered
    # behind the owner's revoke.
    from eth_utils import keccak
    payer = TxSender(w3, Account.from_key(keccak(bytes.fromhex(key.removeprefix("0x")) + b"stage-f-payer")))
    need = max(MIN_BALANCE_WEI // 2, w3.eth.get_balance(owner.address) // 4)
    if w3.eth.get_balance(payer.address) < need // 2:
        owner.wait(owner.send({"to": payer.address, "value": need}, gas=21_000))
    trials = []
    for k in range(args.trials):
        sk = derived_account(f"stagef-session-{addr}-{k}")
        now = w3.eth.get_block("latest")["timestamp"]
        owner.transact(account.functions.grantMandate(sk.address, usdc.address, to_atomic(1), to_atomic(50), now + 3600,
                                                      0, 0, merchants), gas=1_500_000)
        stop = threading.Event()
        sent: list[tuple[float, bytes]] = []
        lock = threading.Lock()

        def pay_loop():
            i = 0
            while not stop.is_set():
                p = Payment(addr, usdc.address, merchants[i % 8], 1000, resource_hash("GET", f"http://stagef/r{k}/{i}"),
                            int.from_bytes(Account.create().key[:16], "big"), int(time.time()) + 600)
                sig = sign_payment(p, BASE_SEPOLIA_CHAIN_ID, sk)
                try:
                    with lock:
                        h = payer.send({"to": addr, "data": account.functions.settlePayment(p.as_tuple(), sig)
                                        ._encode_transaction_data()}, gas=300_000)
                except Exception as exc:  # e.g. out of test ETH: stop this trial's payer
                    print("payer stopped:", type(exc).__name__, str(exc)[:120])
                    return
                sent.append((time.time(), h))
                i += 1
                time.sleep(0.3)

        th = threading.Thread(target=pay_loop, daemon=True)
        th.start()
        time.sleep(2.5)
        submit_block = w3.eth.block_number
        with lock:
            t_rev = time.time()
            h_rev = owner.send({"to": addr, "data": account.functions.revokeMandate(sk.address)._encode_transaction_data()},
                               gas=200_000)
        r_rev = owner.wait(h_rev, timeout=180)
        t_mined = time.time()
        time.sleep(4)
        stop.set()
        th.join(timeout=30)
        receipts = [(t, payer.wait(h, timeout=180)) for t, h in sent]
        after = [r for t, r in receipts if t >= t_rev and r["status"] == 1]
        trials.append({"trial": k, "window_s": t_mined - t_rev, "window_blocks": r_rev["blockNumber"] - submit_block,
                       "sent_after_revoke": sum(1 for t, _ in receipts if t >= t_rev), "v3_count": len(after),
                       "after_revoke_block": sum(1 for _, r in receipts if r["status"] == 1
                                                 and r["blockNumber"] > r_rev["blockNumber"]),
                       "layer": "Base Sepolia (testnet); payer (facilitator) and owner use different keys and the same tip"})
        print(trials[-1], flush=True)
    (out / "gas.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    (out / "revocation_trials.jsonl").write_text("".join(json.dumps(r) + "\n" for r in trials))
    print(f"stage F done: {len(rows)} transactions, {len(trials)} revocation trials -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
