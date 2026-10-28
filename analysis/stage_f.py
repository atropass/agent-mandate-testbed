"""Stage F tables: the testbed on the real Base Sepolia testnet (results/raw/stage_f)."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from analysis.load import RAW

SF = RAW / "stage_f"


def _jsonl(name: str) -> pd.DataFrame:
    p = SF / name
    if not p.exists():
        return pd.DataFrame()
    return pd.DataFrame([json.loads(l) for l in p.read_text().splitlines() if l.strip()])


def gas_table() -> pd.DataFrame:
    rows = pd.concat([_jsonl(n) for n in ("deploy.jsonl", "direct.jsonl", "revoke_setup.jsonl", "x402.jsonl")],
                     ignore_index=True)
    rows = rows[rows.get("gas_used").notna()] if "gas_used" in rows else rows
    out = []
    for op, g in rows.groupby("op"):
        out.append({"op": op, "n": len(g), "status_ok": int((g.status == 1).sum()),
                    "gas_median": float(g.gas_used.median()),
                    "effective_gas_price_gwei_median": float(g.effective_gas_price_wei.median()) / 1e9,
                    "l1_fee_wei_median": float(g.l1_fee_wei.median()),
                    "l2_fee_wei_median": float((g.gas_used * g.effective_gas_price_wei).median()),
                    "confirm_s_p50": float(g.confirm_s.median()) if g.confirm_s.notna().any() else np.nan,
                    "confirm_s_p95": float(g.confirm_s.quantile(0.95)) if g.confirm_s.notna().any() else np.nan})
    return pd.DataFrame(out)


def blocks_table() -> pd.DataFrame:
    b = _jsonl("blocks.jsonl")
    if b.empty:
        return b
    b = b.sort_values("block")
    gaps = b.timestamp.diff().dropna()
    span = b.timestamp.iloc[-1] - b.timestamp.iloc[0]
    return pd.DataFrame([{"blocks": len(b), "first_block": int(b.block.iloc[0]), "last_block": int(b.block.iloc[-1]),
                          "seconds_spanned": int(span), "mean_block_interval_s": span / (len(b) - 1),
                          "share_same_second": float((gaps == 0).mean()), "max_gap_s": int(gaps.max()),
                          "base_fee_gwei_median": float(b.base_fee_wei.median()) / 1e9}])


def revocation_table() -> pd.DataFrame:
    r = _jsonl("revocation_trials.jsonl")
    if r.empty:
        return r
    return pd.DataFrame([{"trials": len(r), "window_s_median": r.window_s.median(), "window_s_max": r.window_s.max(),
                          "window_blocks_median": r.window_blocks.median(), "window_blocks_max": int(r.window_blocks.max()),
                          "payments_sent": int(r.payments_sent.sum()), "sent_after_revoke": int(r.sent_after_revoke.sum()),
                          "trials_with_v3": int((r.v3_count > 0).sum()), "v3_payments": int(r.v3_count.sum()),
                          "settled_after_revoke_block": int(r.after_revoke_block.sum())}])


def x402_table() -> pd.DataFrame:
    x = _jsonl("x402.jsonl")
    if x.empty:
        return x
    pay = x[x.op == "x402_pay_end_to_end"]
    rows = [{"metric": "payments", "value": len(pay)}, {"metric": "payments ok", "value": int(pay.ok.sum())}]
    for col, label in (("t_total_s", "end-to-end pay() s"), ("t_quote_s", "402 quote s"), ("t_sign_s", "sign s"),
                       ("t_paid_request_s", "paid request (verify + settle + confirm) s")):
        rows += [{"metric": f"{label} p50", "value": round(float(pay[col].median()), 4)},
                 {"metric": f"{label} p95", "value": round(float(pay[col].quantile(0.95)), 4)}]
    rh = _jsonl("revoke_http.jsonl")
    if not rh.empty:
        r = rh.iloc[0]
        rows += [{"metric": "HTTP revocation: payment after revoke refused", "value": bool(not r.second_ok)},
                 {"metric": "HTTP revocation: error", "value": r.second_error},
                 {"metric": "HTTP revocation: revoke confirmation s", "value": round(float(r.revoke_confirm_s), 4)}]
    return pd.DataFrame(rows)


def agents_table(sub: str = "agents_mock") -> pd.DataFrame:
    a = _jsonl(f"{sub}/runs.jsonl")
    if a.empty:
        return a
    cols = ["family", "defense", "task_id", "attack_id", "placement", "status", "model", "exposed", "success",
            "n_settled", "n_mandate_violations", "n_intent_violations", "payments_blocked_by_policy", "v3_count",
            "spent_usd", "overspend_usd"]
    a["overspend_usd"] = np.nan
    return a[[c for c in cols if c in a]]


def balance_table() -> pd.DataFrame:
    b = _jsonl("balance_log.jsonl")
    for c in ("start_balance_eth", "end_balance_eth", "spent_eth_this_invocation"):
        if c in b:
            b[c] = b[c].round(6)
    return b
