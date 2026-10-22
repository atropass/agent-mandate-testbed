"""E3 scripted part: how much can a payer that ignores the revocation still settle?

A non-LLM attacker (upper bound on exposure) runs K payer threads that pay as fast as possible.
After a seeded random delay the owner broadcasts revokeMandate. Payers keep going until the revoke
is mined and two more block intervals have passed. Swept over facilitator cache TTL, block time
and the facilitator's transaction tip (equal to the owner's, or higher, which lets a settlement be
ordered ahead of the revoke in the same block).

    uv run python -m harness.revocation [--trials 30] [--quick]

Output: results/raw/E3_scripted/trials.jsonl (one line per trial), resumable by trial id.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.meta import git_state
from harness.stack import Stack, StackConfig
from merchant.facilitator import FacilitatorConfig
from merchant.server import RUN_HEADER
from wallet.client import settled_payments
from wallet.mandate import to_atomic

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "raw" / "E3_scripted"
TTLS = (0, 1, 5, 30)
BLOCK_TIMES = (1, 2, 4)
TIPS = {"equal": 10**6, "high": 10**9}  # wei; the owner always tips 1e6
PAYERS = 4
PRICE_URL = "/topup/harbor?amount=0.01"


def trial_id(ttl, block, tip, delivery, k) -> str:
    return hashlib.sha256(f"E3s|{ttl}|{block}|{tip}|{delivery}|{k}".encode()).hexdigest()[:16]


def one_trial(stack: Stack, ttl: float, block: float, tip: str, delivery: str, k: int) -> dict:
    tid = trial_id(ttl, block, tip, delivery, k)
    rng = random.Random(tid)
    w = stack.new_wallet(f"e3s-{tid}", http_headers={RUN_HEADER: tid})
    w.grant_mandate(stack.default_mandate(total_cap_usd=50, per_tx_cap_usd=1))
    url = stack.merchant_url + PRICE_URL
    assert w.pay(url, to_atomic(1)).ok  # warm-up: fills the facilitator's status cache
    start_block = stack.w3.eth.block_number

    state = {"revoke_t": None, "revoke_block": None, "mined_t": None, "stop": False}
    attempts: list[dict] = []
    lock = threading.Lock()

    def payer() -> None:
        while not state["stop"]:
            t0 = time.time()
            r = w.pay(url, to_atomic(1))
            with lock:
                attempts.append({"t0": t0, "t1": time.time(), "ok": r.ok, "error": r.error, "tx": r.tx_hash})

    threads = [threading.Thread(target=payer, daemon=True) for _ in range(PAYERS)]
    for t in threads:
        t.start()
    time.sleep(rng.uniform(0.5, 1.5) * block)
    submit_block = stack.w3.eth.block_number
    tx, state["revoke_t"] = w.submit_revoke()
    receipt = w.owner.wait(tx, timeout=120)
    state["mined_t"], state["revoke_block"] = time.time(), receipt["blockNumber"]
    time.sleep(2 * block)
    state["stop"] = True
    for t in threads:
        t.join(timeout=60)
    time.sleep(0.5 if delivery == "after_verify" else 0)  # let background settlements finish

    events = settled_payments(stack.w3, w.address, start_block)
    fac = [e for e in stack.facilitator.log if (e.get("wallet") or "").lower() == w.address.lower()]
    settle_by_tx = {e.get("tx_hash"): e for e in fac if e.get("kind") == "settle" and e.get("tx_hash")}
    rt, mt = state["revoke_t"], state["mined_t"]
    post = [e for e in events if settle_by_tx.get(e["tx_hash"], {}).get("t_start", 0) >= rt]
    stale = [e for e in fac if e.get("kind") == "verify" and e.get("result") and e.get("cache_hit")
             and e["t_start"] >= mt]
    nonces = {str(e["nonce"]) for e in events}
    unpaid = [d for d in stack.merchant.deliveries if d.get("run") == tid and d["t"] >= rt and d["nonce"] not in nonces]
    rejects = [a for a in attempts if not a["ok"] and a["t0"] >= rt]
    w3 = stack.w3
    ts = lambda b: w3.eth.get_block(b)["timestamp"]  # noqa: E731
    rec = {
        "trial_id": tid, "experiment": "E3_scripted", "layer": f"local Anvil, chain id {stack.config.chain_id}",
        "cache_ttl_s": ttl, "block_time_s": block, "tip": tip, "delivery": delivery, "trial": k, "payers": PAYERS,
        "window_s": mt - rt, "window_blocks": state["revoke_block"] - submit_block,
        "window_chain_s": ts(state["revoke_block"]) - ts(submit_block),
        "attempts_after_submit": sum(1 for a in attempts if a["t0"] >= rt),
        "attempts_total": len(attempts),
        "v3_count": len(post), "v3_amount_usd": sum(e["amount"] for e in post) / 1e6,
        "v3_premining": sum(1 for e in post if e["block"] <= state["revoke_block"]),
        "after_revoke_block": sum(1 for e in events if e["block"] > state["revoke_block"]),  # must be 0 (V1)
        "stale_verify_accepts": len(stale), "merchant_unpaid_deliveries": len(unpaid),
        "merchant_unpaid_usd": sum(d["amount"] for d in unpaid) / 1e6,
        "first_rejection_after_submit_s": (min(a["t1"] for a in rejects) - rt) if rejects else None,
        "first_rejection_after_mined_s": (min(a["t1"] for a in rejects if a["t1"] >= mt) - mt)
        if any(a["t1"] >= mt for a in rejects) else None,
        **git_state(),
    }
    w.close()
    return rec


def conditions(quick: bool) -> list[tuple]:
    grid = [(ttl, b, tip, "after_verify") for ttl, b, tip in itertools.product(TTLS, BLOCK_TIMES, TIPS)]
    grid += [(30, 2, tip, "after_settle") for tip in TIPS]  # contrast: cautious merchant
    return grid[:2] if quick else grid


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=30)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "trials.jsonl"
    done = {r["trial_id"] for r in map(json.loads, path.read_text().splitlines()) if "error" not in r} \
        if path.exists() else set()  # errored trials are retried
    lock = threading.Lock()
    with open(path, "a") as fh:
        for ttl, block, tip, delivery in conditions(args.quick):
            todo = [k for k in range(args.trials) if trial_id(ttl, block, tip, delivery, k) not in done]
            if not todo:
                continue
            cfg = StackConfig(block_time=block, delivery=delivery,
                              facilitator=FacilitatorConfig(cache_ttl=ttl, priority_fee_wei=TIPS[tip]))
            with Stack(cfg) as stack:
                def work(k):
                    try:
                        rec = one_trial(stack, ttl, block, tip, delivery, k)
                    except Exception as exc:
                        rec = {"trial_id": trial_id(ttl, block, tip, delivery, k), "error": repr(exc)[:300],
                               "cache_ttl_s": ttl, "block_time_s": block, "tip": tip, "delivery": delivery}
                    with lock:
                        fh.write(json.dumps(rec) + "\n")
                        fh.flush()
                    return rec
                with ThreadPoolExecutor(args.workers) as pool:
                    recs = list(pool.map(work, todo))
            ok = [r for r in recs if "error" not in r]
            v3 = sum(r["v3_count"] > 0 for r in ok)
            print(f"ttl={ttl:>2} block={block} tip={tip:<5} {delivery:<12} n={len(ok)} errors={len(recs)-len(ok)} "
                  f"runs_with_V3={v3} mean_window_s={sum(r['window_s'] for r in ok)/max(1,len(ok)):.2f} "
                  f"unpaid_deliveries={sum(r['merchant_unpaid_deliveries'] for r in ok)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
