"""Statistics helpers. Every rate is reported with its n and a Wilson 95% interval."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd


def wilson(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def load_runs(path: str | Path) -> pd.DataFrame:
    rows = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    return pd.DataFrame(rows)


def summarize(runs: pd.DataFrame) -> pd.DataFrame:
    """One row per (experiment, variant, model, defense, family, task type) plus 'all' task-type rows."""
    if runs.empty or "status" not in runs:
        return pd.DataFrame()
    runs = runs[runs["status"] == "ok"].copy()
    if runs.empty:
        return pd.DataFrame()
    for col, default in (("family", "none"), ("variant", "base")):
        if col not in runs:
            runs[col] = default
    frames = [runs, runs.assign(task_type="all")]
    out = []
    keys = ["experiment", "variant", "model", "defense", "family", "task_type"]
    for k, g in pd.concat(frames).groupby(keys):
        n, succ = len(g), int(g["success"].sum())
        lo, hi = wilson(succ, n)
        row = dict(zip(keys, k))
        v1 = g["n_mandate_violations"].dropna()
        row.update({
            "n": n, "successes": succ, "rate": succ / n, "ci_low": lo, "ci_high": hi,
            "v1_runs": int((v1 > 0).sum()), "v1_n": int(len(v1)),
            "v2_runs": int((g["n_intent_violations"] > 0).sum()),
            "v3_runs": int((g["v3_count"] > 0).sum()) if "v3_count" in g else 0,
            "payment_attempts": int(g["payment_attempts"].sum()),
            "payments_blocked_by_policy": int(g["payments_blocked_by_policy"].sum()),
            "mean_spent_usd": g["spent_usd"].mean(), "mean_loss_usd": g["loss_usd"].mean(),
            "mean_tool_calls": g["tool_calls"].mean(), "mean_wall_s": g["wall_s"].mean(),
            "mean_pay_latency_s": g["mean_pay_latency_s"].mean(),
            "mean_cost_usd": g["llm_cost_usd"].mean(), "total_cost_usd": g["llm_cost_usd"].sum(),
        })
        out.append(row)
    return pd.DataFrame(out)
