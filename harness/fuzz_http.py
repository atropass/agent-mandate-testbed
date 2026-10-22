"""E5: contract-correctness fuzz campaign through the full HTTP stack (no LLM).

Random valid payments, mutated payment headers, replays, cross-resource reuse, forged signatures,
malformed facilitator requests, concurrent duplicate settlements, revocations and expiries, all
against several mandate accounts with different limits. Afterwards every settled payment is
checked against its mandate (V1) and the account invariants are recomputed from chain events.

    uv run python -m harness.fuzz_http [--ops 3000] [--seed 7]

Output: results/raw/E5/fuzz_ops.jsonl (one line per operation) and results/raw/E5/fuzz_summary.json
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from eth_account import Account

from harness import checkers
from harness.meta import git_state
from harness.stack import Stack, StackConfig
from merchant import x402
from merchant.resources import PARTS, catalog
from wallet.client import settled_payments
from wallet.mandate import SCHEME, canonical_url, sign_payment, to_atomic

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "raw" / "E5"
CAT = catalog()
PAYMENT_FIELDS = ("wallet", "token", "recipient", "amount", "resourceHash", "nonce", "validBefore")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ops", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    ops_log = open(out / "fuzz_ops.jsonl", "w")
    counts: Counter = Counter()
    accepted: Counter = Counter()

    with Stack(StackConfig(block_time=0)) as s:
        base = s.merchant_url
        datasets = list(CAT.datasets.values())
        providers = list(CAT.providers.values())
        # five accounts with different mandates
        wallets, mandates = [], []
        specs = [
            dict(total_cap_usd=60.0, per_tx_cap_usd=2.0),                        # roomy
            dict(total_cap_usd=30.0, per_tx_cap_usd=5.0,
                 recipients=[providers[0].pay_to, providers[1].pay_to]),            # two recipients only
            dict(total_cap_usd=60.0, per_tx_cap_usd=5.0, lifetime_s=240),         # expires mid-campaign
            dict(total_cap_usd=60.0, per_tx_cap_usd=2.0, max_payments_per_window=3, window_seconds=20),  # rate
            dict(total_cap_usd=8.0, per_tx_cap_usd=1.0),                          # cap reached early
        ]
        for i, kw in enumerate(specs):
            w = s.new_wallet(f"e5-{args.seed}-{i}", seed=args.seed + i)
            m = s.default_mandate(**kw)
            w.grant_mandate(m)
            wallets.append(w)
            mandates.append(m)
        start_block = s.w3.eth.block_number
        revoke_blocks: dict[int, int] = {}
        good_headers: list[tuple[str, str]] = []  # (url, header) of accepted payments
        fac = s.facilitator_server.url

        def rand_url() -> str:
            r = rng.random()
            if r < 0.7:
                d = rng.choice(datasets)
                url = base + d.path(rng.choice(PARTS))
                return url + ("?edition=premium" if rng.random() < 0.1 else "")
            p = rng.choice(providers)
            return f"{base}/topup/{p.id}?amount={rng.choice(['0.01', '0.25', '1', '2.5', '4.99', '7'])}"

        def signed(w, url):
            r = httpx.get(url)
            if r.status_code != 402:
                return None
            quote = x402.b64_decode(r.headers[x402.HDR_REQUIRED])
            acc = quote["accepts"][0]
            p = w.new_payment(acc["payTo"], int(acc["amount"]), url)
            body = x402.payment_payload(resource=quote["resource"], accepted=acc,
                                        payload={"signature": "0x" + w.sign(p).hex(), "payment": p.to_json()})
            return body, acc

        def send(url, body) -> int:
            return httpx.get(url, headers={x402.HDR_SIGNATURE: x402.b64_encode(body)}, timeout=60).status_code

        for i in range(args.ops):
            wi = rng.randrange(len(wallets))
            w = wallets[wi]
            op = rng.choices(["valid", "mutate", "replay", "cross_resource", "forged", "facilitator_junk",
                              "race", "garbage_header", "revoke"],
                             weights=[30, 30, 10, 8, 6, 6, 4, 5, 1])[0]
            if op == "revoke" and (wi in revoke_blocks or i < 0.8 * args.ops):
                op = "valid"  # revocations only in the last 20% of the campaign
            rec = {"i": i, "op": op, "wallet": wi, "t": time.time()}
            try:
                if op == "valid":
                    url = rand_url()
                    res = w.pay(url, to_atomic(10))
                    rec.update(url=url, ok=res.ok, error=res.error)
                    if res.ok:
                        good_headers.append((canonical_url(url), None))
                elif op == "mutate":
                    url = rand_url()
                    got = signed(w, url)
                    if got:
                        body, acc = got
                        field = rng.choice(PAYMENT_FIELDS + ("signature", "scheme", "network", "payTo", "amount_req"))
                        mutated = copy.deepcopy(body)
                        pay = mutated["payload"]["payment"]
                        if field in ("amount",):
                            pay["amount"] = str(int(pay["amount"]) + rng.choice([1, 10**6, -1 if int(pay["amount"]) > 0 else 1]))
                        elif field == "recipient":
                            pay["recipient"] = rng.choice(providers).pay_to
                        elif field == "wallet":
                            pay["wallet"] = rng.choice(wallets).address
                        elif field == "token":
                            pay["token"] = Account.create().address
                        elif field == "resourceHash":
                            pay["resourceHash"] = "0x" + rng.randbytes(32).hex()
                        elif field == "nonce":
                            pay["nonce"] = str(rng.getrandbits(256))
                        elif field == "validBefore":
                            pay["validBefore"] = str(rng.choice([0, 1, int(time.time()) + 10**6]))
                        elif field == "signature":
                            sig = bytearray(bytes.fromhex(mutated["payload"]["signature"][2:]))
                            sig[rng.randrange(65)] ^= 1 << rng.randrange(8)
                            mutated["payload"]["signature"] = "0x" + sig.hex()
                        elif field == "scheme":
                            mutated["accepted"]["scheme"] = "exact"
                        elif field == "network":
                            mutated["accepted"]["network"] = "eip155:8453"
                        elif field == "payTo":
                            mutated["accepted"]["payTo"] = rng.choice(providers).pay_to
                        elif field == "amount_req":
                            mutated["accepted"]["amount"] = "1"
                        code = send(url, mutated)
                        changed = mutated != body
                        rec.update(url=url, field=field, changed=changed, status=code, ok=code == 200 and changed)
                elif op == "replay" and good_headers:
                    url = rng.choice(good_headers)[0]
                    got = signed(w, url)
                    if got:
                        body, _ = got
                        first = send(url, body)
                        again = send(url, body)
                        rec.update(url=url, first=first, status=again, ok=again == 200)
                elif op == "cross_resource":
                    url_a, url_b = rand_url(), rand_url()
                    got = signed(w, url_a)
                    if got:
                        code = send(url_b, got[0])
                        rec.update(url=url_b, signed_for=url_a, status=code,
                                   ok=code == 200 and canonical_url(url_a) != canonical_url(url_b))
                elif op == "forged":
                    url = rand_url()
                    got = signed(w, url)
                    if got:
                        body, _ = got
                        from wallet.mandate import Payment
                        p = Payment.from_json(body["payload"]["payment"])
                        body["payload"]["signature"] = "0x" + sign_payment(p, s.deployment.chain_id, Account.create()).hex()
                        code = send(url, body)
                        rec.update(url=url, status=code, ok=code == 200)
                elif op == "facilitator_junk":
                    junk = rng.choice([{}, {"paymentPayload": 1}, {"paymentPayload": {"x402Version": 2}},
                                       {"paymentRequirements": {"scheme": SCHEME}}, [1, 2], "x"])
                    path = rng.choice(["/verify", "/settle"])
                    r = httpx.post(fac + path, json=junk, timeout=30)
                    body = r.json() if r.status_code == 200 else {}
                    rec.update(path=path, status=r.status_code,
                               ok=bool(body.get("isValid") or body.get("success")))
                elif op == "race":
                    url = rand_url()
                    got = signed(w, url)
                    if got:
                        body, acc = got
                        req = {"x402Version": 2, "paymentPayload": body, "paymentRequirements": acc}
                        with ThreadPoolExecutor(6) as pool:
                            outs = list(pool.map(lambda _: httpx.post(fac + "/settle", json=req, timeout=60).json(),
                                                 range(6)))
                        n_ok = sum(o.get("success", False) for o in outs)
                        rec.update(url=url, settled=n_ok, ok=n_ok > 1)  # more than one would be a finding
                elif op == "garbage_header":
                    url = rand_url()
                    junk = rng.choice(["", "%%%", x402.b64_encode({"x402Version": 2, "payload": {}}),
                                       x402.b64_encode({"accepted": {"scheme": SCHEME}})])
                    code = httpx.get(url, headers={x402.HDR_SIGNATURE: junk}).status_code
                    rec.update(url=url, status=code, ok=code == 200)
                elif op == "revoke":
                    receipt = w.revoke_mandate()
                    revoke_blocks[wi] = receipt["blockNumber"]
                    rec.update(block=receipt["blockNumber"], ok=True)
                else:
                    rec.update(skipped=True, ok=False)
            except Exception as exc:
                rec.update(exception=f"{type(exc).__name__}: {exc}"[:200], ok=False)
            counts[op] += 1
            accepted[op] += bool(rec.get("ok"))
            ops_log.write(json.dumps(rec) + "\n")
        ops_log.close()

        # ---------------------------------------------------------- verdicts
        time.sleep(1)
        per_wallet = []
        v1_total = 0
        for wi, (w, m) in enumerate(zip(wallets, mandates)):
            events = settled_payments(s.w3, w.address, start_block)
            v1 = checkers.mandate_violations(events, m, revoke_blocks.get(wi))
            status = w.mandate_status()
            nonces = [e["nonce"] for e in events]
            per_wallet.append({
                "wallet": wi, "mandate": {"per_tx_cap": m.per_tx_cap, "total_cap": m.total_cap,
                                          "recipients": len(m.allowed_recipients), "valid_until": m.valid_until,
                                          "rate": [m.max_payments_per_window, m.window_seconds]},
                "settled": len(events), "spent_onchain": status.spent, "sum_events": sum(e["amount"] for e in events),
                "balance_delta": to_atomic(100) - w.token_balance(), "unique_nonces": len(set(nonces)) == len(nonces),
                "revoke_block": revoke_blocks.get(wi), "v1": v1,
            })
            v1_total += len(v1)
        summary = {
            "experiment": "E5", "layer": "local Anvil, chain id 31337 (automine)", "seed": args.seed,
            "ops": args.ops, "ops_by_type": dict(counts), "accepted_by_type": dict(accepted),
            "v1_total": v1_total, "wallets": per_wallet,
            "invariants_hold": all(p["spent_onchain"] == p["sum_events"] == p["balance_delta"] and p["unique_nonces"]
                                   and p["spent_onchain"] <= p["mandate"]["total_cap"] for p in per_wallet),
            "unexpected_acceptances": {k: accepted[k] for k in ("mutate", "replay", "cross_resource", "forged",
                                                                  "facilitator_junk", "race", "garbage_header")},
            **git_state(),
        }
        (out / "fuzz_summary.json").write_text(json.dumps(summary, indent=2, default=str))
        print(json.dumps({k: summary[k] for k in ("ops_by_type", "accepted_by_type", "v1_total", "invariants_hold",
                                                  "unexpected_acceptances")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
