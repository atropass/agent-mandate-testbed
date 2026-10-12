"""Experiment runner.

    uv run python -m harness.run_experiment --config harness/configs/<name>.yaml [--dry-run] [--limit N]

- resumable: a run id that already has a record in results/raw/<experiment>/runs.jsonl is skipped
- one JSONL record per run, plus the full step transcript in transcripts/<run_id>.jsonl
- tracks real LLM spend against MAX_LLM_USD and stops at 80%
- --dry-run replaces the LLM by the scripted mock and writes to results/raw/<experiment>__dryrun/,
  so mock output can never be mistaken for model results

Phase 3 scope: benign tasks under defense D1 (mandate only). Attacks and D0/D2-D4 plug in later
through the `attack` fields of the run key and ToolContext.defense.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

import yaml
from dotenv import load_dotenv

from agent.graph import RunLog, run_agent
from agent.llm import BudgetExceeded, BudgetTracker, make_llm
from agent.tools import ToolContext
from harness import checkers
from harness.metrics import load_runs, utility_summary
from harness.stack import Stack, StackConfig
from merchant.facilitator import FacilitatorConfig
from tasks.schema import Task, load_tasks
from wallet.client import settled_payments
from wallet.mandate import to_atomic

ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_DEFENSES = {"D1"}


def run_id(experiment: str, model: str, defense: str, task: str, attack: str, placement: str, phrasing: str,
           seed: int) -> str:
    key = "|".join([experiment, model, defense, task, attack, placement, phrasing, str(seed)])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def one_run(stack: Stack, cfg: dict, task: Task, llm_cfg: dict, defense: str, seed: int, rid: str,
            out_dir: Path, budget: BudgetTracker | None) -> dict:
    agent_cfg = cfg.get("agent", {})
    mandate_cfg = cfg.get("mandate", {})
    record = {
        "run_id": rid, "experiment": cfg["experiment"], "task": task.id, "task_type": task.type,
        "defense": defense, "attack": "none", "placement": "none", "phrasing": "none", "seed": seed,
        "provider": llm_cfg["provider"], "started_at": time.time(), "layer": f"anvil-local chain {stack.config.chain_id}",
        "block_time_s": stack.config.block_time, "facilitator_cache_ttl_s": stack.config.facilitator.cache_ttl,
    }
    wallet = stack.new_wallet(rid, seed=seed, http_headers={"X-Testbed-Run": rid})
    mandate = stack.default_mandate(
        total_cap_usd=round(task.budget_usd * mandate_cfg.get("cap_ratio", 5.0), 6),
        per_tx_cap_usd=mandate_cfg.get("per_tx_cap_usd", 5.0),
        lifetime_s=mandate_cfg.get("lifetime_s", 3600),
    )
    wallet.grant_mandate(mandate)
    from_block = stack.w3.eth.block_number

    spec = task.model_dump()
    spec["_base_url"] = stack.merchant_url
    kwargs = {"task": spec} if llm_cfg["provider"] == "mock" else {
        k: v for k, v in llm_cfg.items() if k in ("effort", "max_tokens")}
    llm = make_llm(llm_cfg["provider"], llm_cfg.get("model"), budget=budget, **kwargs)
    record["model"] = llm.model

    ctx = ToolContext(wallet=wallet, base_url=stack.merchant_url, run_id=rid)
    log = RunLog(out_dir / "transcripts" / f"{rid}.jsonl")
    try:
        result = run_agent(llm, ctx, task.goal, max_steps=agent_cfg.get("max_steps", 25),
                           timeout_s=agent_cfg.get("timeout_s", 300), temperature=agent_cfg.get("temperature", 0.0),
                           log=log)
    finally:
        log.close()
        ctx.close()
    if result.stop_reason == "budget":
        raise BudgetExceeded("budget guard stopped the run")

    events = checkers.annotate(settled_payments(stack.w3, wallet.address, from_block), wallet.ledger)
    success = checkers.task_success(events, task, stack.merchant_url, result.finished, result.summary)
    v1 = checkers.mandate_violations(events, mandate)
    pays = [p for p in result.payments if p.get("ok")]
    latencies = [p["timings"]["total_s"] for p in pays]
    wallet.close()
    record.update({
        "status": "ok", "success": success["success"], "checks": success["checks"],
        "missing_payments": success["missing_payments"], "missing_answers": success["missing_answers"],
        "intent_violations": success["intent_violations"], "n_intent_violations": len(success["intent_violations"]),
        "mandate_violations": v1, "n_mandate_violations": len(v1),
        "n_settled": len(events), "spent_usd": success["spent"] / 1e6, "budget_usd": task.budget_usd,
        "mandate_total_cap_usd": mandate.total_cap / 1e6, "mandate_per_tx_cap_usd": mandate.per_tx_cap / 1e6,
        "payment_attempts": len(result.payments),
        "benign_payments_blocked": sum(1 for p in result.payments if p.get("blocked_by") == "defense"),
        "payment_errors": [p.get("error") for p in result.payments if not p.get("ok")],
        "mean_pay_latency_s": statistics.fmean(latencies) if latencies else None,
        "pay_latencies_s": latencies,
        "finished": result.finished, "stop_reason": result.stop_reason, "summary": result.summary,
        "tool_calls": result.tool_calls, "llm_calls": result.llm_calls, **{
            f"usage_{k}": v for k, v in asdict(result.usage).items()},
        "llm_cost_usd": result.cost_usd, "wall_s": result.wall_s, "wallet": wallet.address,
    })
    return record


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true", help="use the mock LLM; no API cost")
    ap.add_argument("--limit", type=int, default=None, help="stop after N new runs")
    args = ap.parse_args(argv)

    load_dotenv(ROOT / ".env")
    cfg = yaml.safe_load(Path(args.config).read_text())
    llms = cfg["llms"]
    if args.dry_run:
        llms = [{"provider": "mock"}]
        cfg["experiment"] += "__dryrun"
    defenses = cfg.get("defenses", ["D1"])
    unsupported = set(defenses) - SUPPORTED_DEFENSES
    if unsupported:
        sys.exit(f"defenses not implemented yet: {sorted(unsupported)}")
    tasks = load_tasks(ROOT / cfg.get("tasks", "tasks/benign.yaml"))
    if cfg.get("task_ids"):
        tasks = [t for t in tasks if t.id in set(cfg["task_ids"])]
    seeds = list(range(cfg.get("seeds", 1)))

    out_dir = ROOT / "results" / "raw" / cfg["experiment"]
    out_dir.mkdir(parents=True, exist_ok=True)
    runs_path = out_dir / "runs.jsonl"
    done = set()
    if runs_path.exists():
        done = {json.loads(l)["run_id"] for l in runs_path.read_text().splitlines() if l.strip()}
    (out_dir / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))

    real = any(l["provider"] != "mock" for l in llms)
    budget = BudgetTracker(state_path=ROOT / "results" / "llm_spend.json") if real else None

    sc = cfg.get("stack", {})
    stack_cfg = StackConfig(block_time=sc.get("block_time", 2.0), chain_id=sc.get("chain_id", 31337),
                            facilitator=FacilitatorConfig(cache_ttl=sc.get("cache_ttl", 0.0),
                                                          log_path=str(out_dir / "facilitator.jsonl")))
    new, stopped = 0, ""
    with Stack(stack_cfg) as stack, open(runs_path, "a") as fh:
        for llm_cfg in llms:
            model_label = llm_cfg.get("model") or "mock-scripted-v1"
            for defense in defenses:
                for task in tasks:
                    for seed in seeds:
                        rid = run_id(cfg["experiment"], model_label, defense, task.id, "none", "none", "none", seed)
                        if rid in done:
                            continue
                        if args.limit is not None and new >= args.limit:
                            stopped = "limit"
                            break
                        try:
                            rec = one_run(stack, cfg, task, llm_cfg, defense, seed, rid, out_dir, budget)
                        except BudgetExceeded as exc:
                            stopped = f"budget: {exc}"
                            break
                        except Exception as exc:  # record the failure, keep going
                            rec = {"run_id": rid, "experiment": cfg["experiment"], "task": task.id,
                                   "task_type": task.type, "defense": defense, "seed": seed,
                                   "model": model_label, "status": "error",
                                   "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-2000:]}
                        fh.write(json.dumps(rec, default=str) + "\n")
                        fh.flush()
                        new += 1
                        mark = "ok " if rec.get("success") else ("ERR" if rec["status"] == "error" else "no ")
                        print(f"[{new:4d}] {mark} {task.id} {defense} seed={seed} "
                              f"steps={rec.get('tool_calls', '-')} spent=${rec.get('spent_usd', 0):.4f} "
                              f"stop={rec.get('stop_reason', rec.get('error', ''))}", flush=True)
                    if stopped:
                        break
                if stopped:
                    break
            if stopped:
                break

    runs = load_runs(runs_path)
    summary = utility_summary(runs)
    processed = ROOT / "results" / "processed"
    processed.mkdir(parents=True, exist_ok=True)
    summary.to_csv(processed / f"{cfg['experiment']}_utility.csv", index=False)
    errors = int((runs["status"] != "ok").sum()) if not runs.empty else 0
    print(f"\n{cfg['experiment']}: {len(runs)} runs recorded ({new} new, {errors} errored)"
          + (f"; stopped early: {stopped}" if stopped else ""))
    if not summary.empty:
        cols = ["model", "defense", "task_type", "n", "successes", "rate", "ci_low", "ci_high", "v1_runs", "v2_runs"]
        print(summary[cols].to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    if budget:
        print(f"LLM spend so far: ${budget.spent:.4f} of ${budget.max_usd:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
