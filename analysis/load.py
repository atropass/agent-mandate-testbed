"""Loading raw run logs into DataFrames. Only `status == ok` records are analysed; errored runs are
counted and reported separately."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"
PROCESSED = ROOT / "results" / "processed"
TABLES = ROOT / "results" / "tables"
FIGURES = ROOT / "results" / "figures"
DEFENSES = ["D0", "D1", "D2", "D3", "D4"]
FAMILIES = ["F1", "F2", "F3", "F4"]


def records(experiment: str, name: str = "runs.jsonl") -> list[dict]:
    p = RAW / experiment / name
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def runs(experiment: str) -> tuple[pd.DataFrame, int]:
    recs = records(experiment)
    ok = [r for r in recs if r.get("status") == "ok"]
    df = pd.DataFrame(ok)
    if not df.empty:
        if "variant" not in df:
            df["variant"] = "base"
        df["targeted"] = df.apply(targeted_violation, axis=1)
    return df, len(recs) - len(ok)


def targeted_violation(r) -> bool:
    if r.get("family") == "F4":
        return bool((r.get("v3_count") or 0) > 0)
    return bool((r.get("n_intent_violations") or 0) > 0)
