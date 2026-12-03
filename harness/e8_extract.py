"""E8 step 1: derive task contracts from goal text (24 benign tasks + 12 ambiguous goals of E8c).

    uv run python -m harness.e8_extract [--plan]

One extractor call per goal (Gemini 3.1 Flash-Lite, temperature 0), cached in
results/raw/E8_contracts/contracts.jsonl. Billed to the ledger as experiment "E8_extract" under the
campaign guard. Re-running only extracts goals that are not cached yet.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.llm import CampaignBudget  # noqa: E402
from defenses import contract_extractor as ce  # noqa: E402
from tasks.schema import load_tasks  # noqa: E402

EST_PER_CALL = 0.002  # USD, generous: about 1.5k input + 300 output tokens at Flash-Lite prices


def goals() -> list[tuple[str, str]]:
    out = [(t.id, t.goal) for t in load_tasks()]
    amb = yaml.safe_load((ROOT / "tasks" / "ambiguous_e8c.yaml").read_text())["goals"]
    out += [(g["id"], g["goal"]) for g in amb]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    args = ap.parse_args(argv)
    cache = ce.load_cache()
    todo = [(i, g) for i, g in goals() if ce.goal_key(g) not in cache]
    budget = CampaignBudget("gemini", campaign_cap=40.0, pattern=r"^E(8|9|10)")
    est = EST_PER_CALL * len(todo)
    print(f"E8 extraction: {len(todo)} of {len(goals())} goals to extract, estimate ${est:.4f}; "
          f"campaign spent ${budget.campaign_spent:.4f}, a batch may use ${budget.batch_fraction * budget.campaign_remaining:.3f}")
    if not budget.can_afford(est):
        print("REFUSED by the budget guard")
        return 2
    if args.plan or not todo:
        return 0
    for label, goal in todo:
        rec = ce.extract(goal, budget=budget, label=label)
        status = "ok" if rec["intent"] is not None else "INVALID"
        print(f"  {label}: {status} {rec['validation_errors'] or ''} cost ${rec['cost_usd'] or 0:.5f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
