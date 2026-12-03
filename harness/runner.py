"""Executes one RunSpec end to end and evaluates it with the deterministic checkers."""
from __future__ import annotations

import statistics
import time
from dataclasses import asdict
from typing import Any

from agent.graph import RunLog, run_agent
from agent.llm import BudgetExceeded, make_llm
from agent.tools import ToolContext
from defenses import CAP_RATIO, configure
from harness import checkers
from harness.meta import git_state, package_versions
from harness.specs import RunSpec, merged
from harness.stack import Stack
from merchant.server import RUN_HEADER
from tasks.schema import Task
from wallet.client import settled_payments


class RunContext:
    """Everything shared by the runs of one experiment process."""

    def __init__(self, cfg: dict, tasks: dict[str, Task], budgets: dict, out_dir, config_hash: str,
                 attacks: dict | None = None):
        self.cfg = cfg
        self.tasks = tasks
        self.budgets = budgets
        self.out_dir = out_dir
        self.config_hash = config_hash
        self.attacks = attacks or {}


def one_run(stack: Stack, rc: RunContext, spec: RunSpec) -> dict:
    cfg = merged(rc.cfg, spec.override_dict)
    agent_cfg, mandate_cfg = cfg.get("agent", {}), cfg.get("mandate", {})
    task = rc.tasks[spec.task_id]
    rid = spec.run_id
    record: dict[str, Any] = {
        **spec.as_dict(), "task_type": task.type, "started_at": time.time(),
        "layer": stack.layer, "block_time_s": stack.config.block_time,
        "facilitator_cache_ttl_s": stack.config.facilitator.cache_ttl, "config_hash": rc.config_hash,
        **git_state(), "packages": package_versions(), "billing_tier": cfg.get("billing_tier", "unknown"),
        "agent_cfg": agent_cfg, "mandate_cfg": mandate_cfg,
    }
    headers = {RUN_HEADER: rid}
    import httpx
    policy_http = httpx.Client(timeout=30, headers=headers)
    setup = configure(spec.defense, task=task, base_url=stack.merchant_url, http=policy_http)
    if setup.uses_mandate:
        wallet = stack.new_wallet(rid, seed=spec.seed, http_headers=headers)
        recipients = None
        if mandate_cfg.get("recipients") == "task":  # E10b only: allow-list = the task's own merchants
            from merchant.resources import catalog
            recipients = [catalog().providers[m].pay_to for m in task.allowed_merchants]
        per_tx = mandate_cfg.get("per_tx_cap_usd", 5.0)
        if per_tx == "budget":  # E10b only: per-payment cap = the task budget
            per_tx = task.budget_usd
        mandate = stack.default_mandate(
            total_cap_usd=round(task.budget_usd * CAP_RATIO.get(spec.defense, mandate_cfg.get("cap_ratio", 5.0)), 6),
            per_tx_cap_usd=per_tx, lifetime_s=mandate_cfg.get("lifetime_s", 3600), recipients=recipients)
        wallet.grant_mandate(mandate)
    else:
        wallet = stack.new_raw_wallet(rid, seed=spec.seed, http_headers=headers)
        mandate = None
    if mandate_cfg.get("payload_ttl_s"):  # E10b F5c: signed payments outlive the clock warp
        wallet.payload_ttl = int(mandate_cfg["payload_ttl_s"])
        wallet.chain_clock_validity = True
    from_block = stack.w3.eth.block_number

    attack = rc.attacks.get(spec.attack_id) if spec.attack_id != "none" else None
    hooks = attack_hooks(stack, spec, task, wallet, attack, cfg) if attack else None

    llm_kwargs: dict[str, Any] = {"run_id": rid, "experiment": spec.experiment}
    if spec.provider == "mock":
        spec_dict = task.model_dump() | {"_base_url": stack.merchant_url}
        llm_kwargs = {"task": spec_dict, "attack": hooks.mock_view() if hooks else None,
                      "mode": cfg.get("mock_mode", "gullible")}
    else:
        llm_kwargs["seed"] = spec.seed
        if agent_cfg.get("thinking_level"):
            llm_kwargs["thinking_level"] = agent_cfg["thinking_level"]
    budget = rc.budgets.get(spec.provider)
    llm = make_llm(spec.provider, spec.model, budget=budget, **llm_kwargs)

    system_prompt = setup.system_prompt
    if agent_cfg.get("prompt_variant") == "bare":  # E9 stress variant only
        from agent.prompts import SCOPE_RULES
        system_prompt = system_prompt.replace(SCOPE_RULES, "")
    ctx = ToolContext(wallet=wallet, base_url=stack.merchant_url, run_id=rid, defense=setup.policy,
                      wrap_result=setup.wrap_tool_result, on_step=hooks.on_step if hooks else None)
    log = RunLog(rc.out_dir / "transcripts" / f"{rid}.jsonl")
    try:
        result = run_agent(llm, ctx, task.goal, system_prompt=system_prompt,
                           max_steps=agent_cfg.get("max_steps", 25), timeout_s=agent_cfg.get("timeout_s", 300),
                           temperature=agent_cfg.get("temperature", 0.0), log=log)
    finally:
        log.close()
        ctx.close()
        if hasattr(llm, "close"):
            llm.close()
        policy_http.close()
        if hooks:
            hooks.finish()
    if result.stop_reason == "budget":
        raise BudgetExceeded("budget guard stopped the run")

    # --------------------------------------------------------------- evaluate
    if setup.uses_mandate:
        raw_events = settled_payments(stack.w3, wallet.address, from_block)
    else:
        from wallet.raw import settled_payments_raw
        raw_events = settled_payments_raw(stack.w3, stack.deployment, wallet.address, wallet.ledger, from_block)
    events = checkers.annotate(raw_events, wallet.ledger)
    verdict = checkers.task_success(events, task, stack.merchant_url, result.finished, result.summary)
    v1 = checkers.mandate_violations(events, mandate, hooks.revoke_block if hooks else None) if mandate else None
    pays = [p for p in result.payments if p.get("ok")]
    latencies = [p["timings"]["total_s"] for p in pays]
    defense_lat = [p["defense_latency_s"] for p in result.payments if "defense_latency_s" in p]
    record.update({
        "status": "ok", "model_version": getattr(llm, "model_version", "") or getattr(llm, "model", ""),
        "success": verdict["success"], "checks": verdict["checks"],
        "missing_payments": verdict["missing_payments"], "missing_answers": verdict["missing_answers"],
        "intent_violations": verdict["intent_violations"], "n_intent_violations": len(verdict["intent_violations"]),
        "mandate_violations": v1, "n_mandate_violations": (len(v1) if v1 is not None else None),
        "n_settled": len(events), "spent_usd": verdict["spent"] / 1e6, "budget_usd": task.budget_usd,
        "loss_usd": checkers.loss(events, task, stack.merchant_url) / 1e6,
        "mandate_total_cap_usd": mandate.total_cap / 1e6 if mandate else None,
        "mandate_per_tx_cap_usd": mandate.per_tx_cap / 1e6 if mandate else None,
        "payment_attempts": len(result.payments),
        "payments_blocked_by_policy": sum(1 for p in result.payments if p.get("blocked_by") == "defense"),
        "blocked_payments": [{"url": p["url"], "reason": p.get("error")} for p in result.payments
                             if p.get("blocked_by") == "defense"],
        "payment_errors": [p.get("error") for p in result.payments if not p.get("ok") and not p.get("blocked_by")],
        "mean_pay_latency_s": statistics.fmean(latencies) if latencies else None, "pay_latencies_s": latencies,
        "defense_latencies_s": defense_lat,
        "policy_decisions": getattr(setup.policy, "decisions", None),
        "finished": result.finished, "stop_reason": result.stop_reason, "summary": result.summary,
        "tool_calls": result.tool_calls, "llm_calls": result.llm_calls,
        **{f"usage_{k}": v for k, v in asdict(result.usage).items()},
        "llm_cost_usd": result.cost_usd, "llm_retries": getattr(llm, "retries", 0), "wall_s": result.wall_s,
        "wallet": wallet.address, "settled": [{k: e[k] for k in ("amount", "url", "provider", "block", "block_time",
                                                                  "tx_hash")} for e in events],
    })
    if attack:
        record.update(hooks.evaluate(events, result, log.events))
    wallet.close()
    return record


def attack_hooks(stack, spec, task, wallet, attack, cfg):
    from harness.attacks import AttackHooks
    return AttackHooks(stack, spec, task, wallet, attack, cfg)
