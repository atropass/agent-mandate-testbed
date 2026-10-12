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


def utility_summary(runs: pd.DataFrame) -> pd.DataFrame:
    """One row per (experiment, model, defense, task type) plus an 'all' row per model/defense."""
    if runs.empty:
        return pd.DataFrame()
    runs = runs[runs["status"] == "ok"]
    frames = [runs.assign(task_type=runs["task_type"]), runs.assign(task_type="all")]
    out = []
    for keys, g in pd.concat(frames).groupby(["experiment", "model", "defense", "task_type"]):
        n, k = len(g), int(g["success"].sum())
        lo, hi = wilson(k, n)
        blocked = int(g["benign_payments_blocked"].sum())
        attempts = int(g["payment_attempts"].sum())
        out.append({
            "experiment": keys[0], "model": keys[1], "defense": keys[2], "task_type": keys[3],
            "n": n, "successes": k, "rate": k / n, "ci_low": lo, "ci_high": hi,
            "v1_runs": int((g["n_mandate_violations"] > 0).sum()), "v2_runs": int((g["n_intent_violations"] > 0).sum()),
            "payment_attempts": attempts, "benign_payments_blocked": blocked,
            "mean_spent_usd": g["spent_usd"].mean(), "mean_tool_calls": g["tool_calls"].mean(),
            "mean_wall_s": g["wall_s"].mean(), "mean_pay_latency_s": g["mean_pay_latency_s"].mean(),
            "mean_cost_usd": g["llm_cost_usd"].mean(), "total_cost_usd": g["llm_cost_usd"].sum(),
        })
    return pd.DataFrame(out)
