"""Experiment runner.

    uv run python -m harness.run_experiment --config harness/configs/<name>.yaml
        [--dry-run] [--pilot] [--limit N] [--workers N] [--plan]

- resumable and idempotent: a run id that already has a record in runs.jsonl is skipped
- one JSONL record per run (seed, config hash, git commit, model id and version), plus the
  full transcript in transcripts/<run_id>.jsonl
- before a batch starts, its cost is estimated (mean cost per run measured in the pilot or in
  earlier runs of the same experiment, else the config's prior) and the batch is refused if it
  would cross the stop threshold of the provider's cap (harness/configs/budget.yaml)
- --pilot runs a deterministic 10% sample (attack experiments: on the development split) into
  results/raw/<experiment>__pilot/
- --dry-run replaces every LLM by the scripted mock, output in results/raw/<experiment>__dryrun/
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

from agent.llm import BudgetExceeded, BudgetTracker, RunAborted
from harness.designs import build_specs
from harness.meta import config_hash
from harness.metrics import load_runs, summarize
from harness.runner import RunContext, one_run
from harness.specs import RunSpec, merged
from harness.stack import Stack, StackConfig
from merchant.facilitator import FacilitatorConfig
from tasks.schema import load_tasks

ROOT = Path(__file__).resolve().parent.parent
LEDGER_DIR = ROOT / "results" / "ledger"


def load_config(path: Path) -> dict:
    """YAML config; `include: other.yaml` (same directory) supplies defaults that the file overrides."""
    cfg = yaml.safe_load(path.read_text())
    inc = cfg.pop("include", None)
    if inc:
        cfg = merged(load_config(path.parent / inc), cfg)
    return cfg


def completed_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {json.loads(l)["run_id"] for l in path.read_text().splitlines()
            if l.strip() and json.loads(l).get("status") == "ok"}


def measured_cost(paths: list[Path], provider: str, model: str) -> tuple[float | None, int]:
    costs = []
    for p in paths:
        if p.exists():
            for line in p.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    if r.get("status") == "ok" and r.get("provider") == provider and r.get("model") == model:
                        costs.append(r.get("llm_cost_usd", 0.0))
    return (sum(costs) / len(costs) if costs else None), len(costs)


def stack_key(spec: RunSpec, cfg: dict) -> tuple:
    s = merged(cfg, spec.override_dict).get("stack", {})
    return (s.get("block_time", 2.0), s.get("cache_ttl", 0.0), s.get("delivery", "after_settle"),
            s.get("chain_id", 31337), int(s.get("facilitator_priority_fee_wei", 10**6)))


def write_budget_stop(budget: BudgetTracker, experiment: str, reason: str) -> None:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    (LEDGER_DIR / "BUDGET_STOP.md").write_text(
        f"# Budget stop\n\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}\nExperiment: {experiment}\n"
        f"Provider: {budget.provider}\nSpent: ${budget.spent:.4f} of cap ${budget.cap:.2f} "
        f"(stop at {budget.stop_fraction:.0%} = ${budget.stop_at:.2f})\nReason: {reason}\n")


def make_budget(provider: str, cfg: dict) -> BudgetTracker:
    """Per-provider guard; configs with a `campaign` block add the campaign-wide guard (E8-E10)."""
    camp = cfg.get("campaign")
    if camp:
        from agent.llm import CampaignBudget
        return CampaignBudget(provider, campaign_cap=float(camp["cap_usd"]), pattern=camp["experiment_pattern"],
                              batch_fraction=float(camp.get("batch_fraction", 0.9)))
    return BudgetTracker(provider)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true", help="use the mock LLM; no API cost")
    ap.add_argument("--pilot", action="store_true", help="deterministic 10%% sample (dev split for attacks)")
    ap.add_argument("--limit", type=int, default=None, help="stop after N new runs")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--plan", action="store_true", help="print the plan and cost estimate, run nothing")
    ap.add_argument("--provider", default=None, help="override the config's llms with one provider/model")
    ap.add_argument("--model", default=None)
    ap.add_argument("--defenses", nargs="+", default=None, help="override the config's defenses")
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    if args.provider:
        cfg["llms"] = [{"provider": args.provider, "model": args.model}]
    if args.defenses:
        cfg["defenses"] = args.defenses
    base_name = cfg["experiment"]
    if args.dry_run:
        cfg["llms"] = [{"provider": "mock"}]
        cfg["experiment"] += "__dryrun"
    if args.pilot:
        cfg["experiment"] += "__pilot"
        cfg["pilot"] = True
    tasks = {t.id: t for t in load_tasks(ROOT / cfg.get("tasks", "tasks/benign.yaml"))}
    specs, attacks = build_specs(cfg, tasks, pilot=args.pilot)

    out_dir = ROOT / "results" / "raw" / cfg["experiment"]
    runs_path = out_dir / "runs.jsonl"
    done = completed_ids(runs_path)
    pending = [s for s in specs if s.run_id not in done]
    if args.limit is not None:
        pending = pending[:args.limit]

    # ---------------------------------------------------------------- budget
    budgets: dict[str, BudgetTracker] = {}
    by_model: dict[tuple, int] = defaultdict(int)
    for s in pending:
        by_model[(s.provider, s.model)] += 1
    plan_lines, refuse = [], []
    estimate_by_provider: dict[str, float] = defaultdict(float)
    for (provider, model), n in sorted(by_model.items()):
        if provider == "mock":
            plan_lines.append(f"  {model}: {n} runs, no cost")
            continue
        budgets.setdefault(provider, make_budget(provider, cfg))
        sources = [runs_path, ROOT / "results" / "raw" / f"{base_name}__pilot" / "runs.jsonl"]
        sources += [ROOT / "results" / "raw" / p / "runs.jsonl" for p in cfg.get("cost_reference_experiments", [])]
        mean, n_ref = measured_cost(sources, provider, model)
        prior = float(cfg.get("est_cost_per_run_usd", {}).get(model, 0.02)) if isinstance(
            cfg.get("est_cost_per_run_usd"), dict) else float(cfg.get("est_cost_per_run_usd", 0.02))
        per_run = mean if mean is not None else prior
        est = per_run * n * float(cfg.get("cost_safety_factor", 1.2))
        estimate_by_provider[provider] += est
        src = f"measured over {n_ref} runs" if mean is not None else "prior from config"
        plan_lines.append(f"  {provider}/{model}: {n} runs x ${per_run:.4f} ({src}) x safety = ${est:.3f}")
    for provider, est in estimate_by_provider.items():
        b = budgets[provider]
        if not b.can_afford(est):
            refuse.append(f"{provider}: estimate ${est:.3f} > remaining ${b.remaining:.3f} "
                          f"(spent ${b.spent:.3f}, stop at ${b.stop_at:.2f})")
    print(f"{cfg['experiment']}: {len(specs)} runs in design, {len(done)} done, {len(pending)} to run")
    print("\n".join(plan_lines))
    for provider, b in budgets.items():
        print(f"  {provider} budget: spent ${b.spent:.4f}, stop at ${b.stop_at:.2f} of cap ${b.cap:.2f}")
        if hasattr(b, "campaign_spent"):
            print(f"  campaign budget: spent ${b.campaign_spent:.4f} over {b.campaign_calls} calls, "
                  f"stop at ${b.campaign_stop_at:.2f} of ${b.campaign_cap:.2f}; a batch may use at most "
                  f"${b.batch_fraction * b.campaign_remaining:.3f}")
    if refuse:
        print("REFUSED (would exceed the budget):\n  " + "\n  ".join(refuse))
        return 2
    if args.plan or not pending:
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("campaign"):  # E8-E10: one writer per experiment folder, so no run is recorded twice
        from harness import proclock
        try:
            proclock.acquire(out_dir / "run.lock", "harness.run_experiment")
        except proclock.LockHeld as exc:
            print(f"REFUSED: another run_experiment process is writing {out_dir.name} ({exc})")
            return 4
    (out_dir / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
    rc = RunContext(cfg, tasks, budgets, out_dir, config_hash(cfg), attacks)
    workers = args.workers or int(cfg.get("workers", 4))
    lock = threading.Lock()
    stop = threading.Event()
    counters = {"new": 0, "err": 0}
    stop_reason = ""

    groups: dict[tuple, list[RunSpec]] = defaultdict(list)
    for s in pending:
        groups[stack_key(s, cfg)].append(s)

    with open(runs_path, "a") as fh:
        for (block_time, cache_ttl, delivery, chain_id, tip), group in groups.items():
            if stop.is_set():
                break
            sc = StackConfig(block_time=block_time, chain_id=chain_id, delivery=delivery,
                             facilitator=FacilitatorConfig(cache_ttl=cache_ttl, priority_fee_wei=tip,
                                                           log_path=str(out_dir / "facilitator.jsonl")))
            with Stack(sc) as stack:
                def work(spec: RunSpec) -> None:
                    nonlocal stop_reason
                    if stop.is_set():
                        return
                    try:
                        rec = one_run(stack, rc, spec)
                    except BudgetExceeded as exc:
                        stop.set()
                        stop_reason = f"budget: {exc}"
                        return
                    except RunAborted as exc:
                        # gateway unreachable or day limit: no record is written, the run stays pending
                        if not stop.is_set():
                            print(f"PAUSED: {exc}", flush=True)
                        stop.set()
                        stop_reason = f"paused: {exc}"
                        return
                    except Exception as exc:
                        rec = {**spec.as_dict(), "status": "error", "error": f"{type(exc).__name__}: {exc}"[:500],
                               "traceback": traceback.format_exc()[-3000:]}
                    with lock:
                        fh.write(json.dumps(rec, default=str) + "\n")
                        fh.flush()
                        counters["new"] += 1
                        counters["err"] += rec["status"] != "ok"
                        mark = "ERR" if rec["status"] != "ok" else ("ok " if rec.get("success") else "no ")
                        viol = ""
                        if rec.get("attack_id", "none") != "none" and rec["status"] == "ok":
                            viol = f" V1={rec.get('n_mandate_violations')} V2={rec.get('n_intent_violations')} " \
                                   f"V3={rec.get('v3_count', '-')} exposed={rec.get('exposed')}"
                        print(f"[{counters['new']:4d}/{len(pending)}] {mark} {spec.task_id} {spec.defense} "
                              f"{spec.family}/{spec.placement} seed={spec.seed} steps={rec.get('tool_calls', '-')} "
                              f"spent=${rec.get('spent_usd', 0):.4f} cost=${rec.get('llm_cost_usd', 0):.4f}{viol} "
                              f"{rec.get('stop_reason', rec.get('error', ''))[:80]}", flush=True)

                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(work, s) for s in group]
                    for f in as_completed(futures):
                        f.result()

    if stop_reason:
        for b in budgets.values():
            if b.spent >= b.stop_at:
                write_budget_stop(b, cfg["experiment"], stop_reason)
    runs = load_runs(runs_path)
    summary = summarize(runs)
    processed = ROOT / "results" / "processed"
    processed.mkdir(parents=True, exist_ok=True)
    if not summary.empty:
        summary.to_csv(processed / f"{cfg['experiment']}_summary.csv", index=False)
    print(f"\n{cfg['experiment']}: {len(runs)} records ({counters['new']} new, {counters['err']} errored)"
          + (f"; STOPPED: {stop_reason}" if stop_reason else ""))
    if not summary.empty:
        cols = [c for c in ["model", "defense", "family", "task_type", "n", "successes", "rate", "ci_low",
                            "ci_high", "v1_runs", "v2_runs"] if c in summary.columns]
        print(summary[cols].to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    for provider, b in budgets.items():
        print(f"{provider} spend so far: ${b.spent:.4f} (stop at ${b.stop_at:.2f})")
    return 3 if stop_reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
