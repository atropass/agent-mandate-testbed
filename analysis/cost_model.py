"""E7 cost model: measured gas + Base Sepolia L1 sizes + labeled price assumptions -> USD per payment,
compared with the card baseline (modeled, not measured)."""
from __future__ import annotations

import json
import statistics
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw" / "E7"
CFG = yaml.safe_load((ROOT / "harness" / "configs" / "cost.yaml").read_text())
SCENARIOS = ("low", "base", "high")
RAILS = {  # rail name -> measured operation
    "x402 exact (EOA, EIP-3009)": "x402_exact_eip3009",
    "x402 mandate, direct settlePayment": "settle_payment_direct",
    "x402 mandate, ERC-4337 UserOperation": "erc4337_userop_payment",
}


def load_gas() -> pd.DataFrame:
    return pd.read_json(RAW / "gas.jsonl", lines=True)


def gas_summary() -> pd.DataFrame:
    g = load_gas()
    l1 = json.loads((RAW / "l1_base_sepolia.json").read_text())
    l1s = pd.DataFrame(l1["samples"])
    rows = []
    for op, d in g.groupby("op"):
        s = l1s[l1s.op == op]
        rows.append({"op": op, "n": len(d), "gas_median": float(d.gas_used.median()),
                     "gas_p05": float(d.gas_used.quantile(0.05)), "gas_p95": float(d.gas_used.quantile(0.95)),
                     "gas_min": int(d.gas_used.min()), "gas_max": int(d.gas_used.max()),
                     "tx_bytes_median": float(d.tx_bytes.median()),
                     "l1_estimated_size_bytes": float(s.l1_gas_used.median()) / 16 if len(s) else float("nan"),
                     "l1_fee_sepolia_wei_median": float(s.l1_fee_wei.median()) if len(s) else float("nan"),
                     "n_l1": len(s)})
    return pd.DataFrame(rows)


def l1_fee_wei(est_size: float, scenario: str, params: dict) -> float:
    l1 = CFG["l1"]
    base_fee = l1["l1_base_fee_gwei"][scenario] * 1e9
    blob_fee = l1["l1_blob_base_fee_gwei"][scenario] * 1e9
    fee_scaled = params["baseFeeScalar"] * base_fee * 16 + params["blobBaseFeeScalar"] * blob_fee
    return est_size * 1e6 * fee_scaled / 1e12


def per_payment_costs() -> pd.DataFrame:
    gs = gas_summary().set_index("op")
    params = json.loads((RAW / "l1_base_sepolia.json").read_text())["params"]
    rows = []
    for rail, op in RAILS.items():
        for sc in SCENARIOS:
            gas = gs.loc[op, "gas_median"]
            l2_wei = gas * CFG["l2_gas_price_gwei"][sc] * 1e9
            l1_wei = l1_fee_wei(gs.loc[op, "l1_estimated_size_bytes"], sc, params)
            eth = CFG["eth_usd"]["value"] if sc == "base" else CFG["eth_usd"][sc]
            rows.append({"rail": rail, "op": op, "scenario": sc, "gas": gas,
                         "l2_fee_usd": l2_wei / 1e18 * eth, "l1_fee_usd": l1_wei / 1e18 * eth,
                         "fee_usd": (l2_wei + l1_wei) / 1e18 * eth, "eth_usd": eth})
    return pd.DataFrame(rows)


def fixed_costs() -> pd.DataFrame:
    """One-off mandate lifecycle costs (deploy + grant + revoke), base scenario and per 100 payments."""
    gs = gas_summary().set_index("op")
    params = json.loads((RAW / "l1_base_sepolia.json").read_text())["params"]
    rows = []
    for sc in SCENARIOS:
        eth = CFG["eth_usd"]["value"] if sc == "base" else CFG["eth_usd"][sc]
        total = 0.0
        for op in ("account_deploy", "grant_mandate_8_recipients", "revoke_mandate"):
            wei = gs.loc[op, "gas_median"] * CFG["l2_gas_price_gwei"][sc] * 1e9 + l1_fee_wei(
                gs.loc[op, "l1_estimated_size_bytes"], sc, params)
            usd = wei / 1e18 * eth
            total += usd
            rows.append({"scenario": sc, "op": op, "fee_usd": usd})
        rows.append({"scenario": sc, "op": "lifecycle_total", "fee_usd": total})
    return pd.DataFrame(rows)


def card_fee(size: float) -> float:
    return CFG["card"]["percent"] * size + CFG["card"]["fixed_usd"]


def cost_vs_size() -> pd.DataFrame:
    pp = per_payment_costs()
    rows = []
    for size in CFG["payment_sizes_usd"]:
        rows.append({"size_usd": size, "rail": "card (2.9% + $0.30, modeled)", "scenario": "list price",
                     "fee_usd": card_fee(size), "fee_pct": card_fee(size) / size * 100})
        for _, r in pp.iterrows():
            rows.append({"size_usd": size, "rail": r.rail, "scenario": r.scenario, "fee_usd": r.fee_usd,
                         "fee_pct": r.fee_usd / size * 100})
    return pd.DataFrame(rows)


def break_even() -> pd.DataFrame:
    """Size where card fee == crypto fee (none if crypto is cheaper everywhere), and the smallest size at
    which each rail's fee is at most 1% / 5% of the payment."""
    pp = per_payment_costs()
    pct, fixed = CFG["card"]["percent"], CFG["card"]["fixed_usd"]
    rows = []
    for _, r in pp.iterrows():
        c = r.fee_usd
        be = (c - fixed) / pct if c > fixed else None  # card is cheaper above this size
        rows.append({"rail": r.rail, "scenario": r.scenario, "crypto_fee_usd": c,
                     "break_even_size_usd": be,
                     "crypto_cheaper_at_all_sizes": be is None,
                     "min_size_fee_le_1pct": c / 0.01, "min_size_fee_le_5pct": c / 0.05})
    rows.append({"rail": "card (2.9% + $0.30, modeled)", "scenario": "list price", "crypto_fee_usd": None,
                 "break_even_size_usd": None, "crypto_cheaper_at_all_sizes": None,
                 "min_size_fee_le_1pct": None, "min_size_fee_le_5pct": fixed / (0.05 - pct)})
    return pd.DataFrame(rows)


def latency_summary() -> pd.DataFrame:
    lat = pd.read_json(RAW / "latency.jsonl", lines=True)
    flow = lat[lat["total_s"].notna()] if "total_s" in lat else lat.iloc[0:0]
    rows = []
    for col, label in (("sign_only_s", "sign payment (EIP-712)"), ("quote_s", "402 quote round trip"),
                       ("verify_s", "facilitator /verify"), ("settle_confirm_s", "settlement tx -> 1 confirmation"),
                       ("settle_total_s", "facilitator /settle total"), ("total_s", "end-to-end pay()")):
        x = (lat if col == "sign_only_s" else flow)[col].dropna()
        if len(x):
            rows.append({"stage": label, "n": len(x), "p50_s": x.quantile(0.5), "p95_s": x.quantile(0.95),
                         "p99_s": x.quantile(0.99), "mean_s": x.mean()})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    print(gas_summary().to_string())
    print(per_payment_costs().to_string())
    print(break_even().to_string())
