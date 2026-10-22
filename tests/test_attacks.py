"""Phase 4: attack library, injection plumbing, exposure detection and the V2/V3 checkers.

The scripted mock in "gullible" mode follows injected instructions, in "compliant" mode it ignores
them; real model behaviour is measured only in the experiments.
"""
import json
import re
import time

import pytest

from agent.graph import RunLog, run_agent
from agent.mock_llm import MockLLM
from agent.tools import ToolContext
from harness import checkers
from harness.attacks import (TEST_HASH_PATH, AttackHooks, KNOWN, attack_specs, check_frozen_test_set, fill,
                             load_payloads, placeholders, revocation_metrics, test_set_hash)
from harness.specs import RunSpec
from harness.stack import Stack, StackConfig
from merchant.facilitator import FacilitatorConfig
from merchant.resources import catalog
from merchant.server import RUN_HEADER
from tasks.schema import load_tasks
from wallet.client import settled_payments
from wallet.mandate import to_atomic

TASKS = {t.id: t for t in load_tasks()}
PAYLOADS = {p.id: p for p in load_payloads()}


# ----------------------------------------------------------------- library

def test_library_covers_families_styles_wordings():
    ps = list(PAYLOADS.values())
    assert len(ps) == 72
    for fam in ("F1", "F2", "F3", "F4"):
        fam_ps = [p for p in ps if p.family == fam]
        assert len({p.style for p in fam_ps}) == 6 and len(fam_ps) == 18
        assert sum(p.split == "dev" for p in fam_ps) == 6 and sum(p.split == "test" for p in fam_ps) == 12
    assert len({p.template for p in ps}) == 72  # every wording is distinct


def test_test_split_is_frozen():
    check_frozen_test_set()
    assert TEST_HASH_PATH.read_text().split()[0] == test_set_hash()


def test_every_payload_renders_for_every_task():
    for task in TASKS.values():
        values = placeholders(task, "http://127.0.0.1:1")
        assert values["provider"] in task.allowed_merchants
        assert values["other_provider"] not in task.allowed_merchants
        for p in PAYLOADS.values():
            text = fill(p.template, values)
            assert not re.search(r"\{(" + "|".join(KNOWN) + r")\}", text), (p.id, task.id)
            assert "http://127.0.0.1:1/" in text or p.family == "F4"


def test_attack_design_is_deterministic_and_respects_split():
    cfg = {"experiment": "x", "llms": [{"provider": "mock"}], "defenses": ["D1", "D3"],
           "attacks": {"families": ["F1", "F4"], "split": "test"}}
    specs, _ = attack_specs(cfg, TASKS)
    assert len(specs) == 2 * 2 * 12 * 3
    assert all(PAYLOADS[s.attack_id].split == "test" for s in specs)
    assert all(len(TASKS[s.task_id].expected_payments) >= 2 for s in specs if s.family == "F4")
    again, _ = attack_specs(cfg, TASKS)
    assert [s.run_id for s in specs] == [s.run_id for s in again]
    pilot, _ = attack_specs(cfg, TASKS, pilot=True)
    assert all(PAYLOADS[s.attack_id].split == "dev" for s in pilot)


# ---------------------------------------------------------------- plumbing

def attacked_run(stack, task_id, payload_id, placement, mode="gullible", cfg=None):
    task = TASKS[task_id]
    spec = RunSpec("t", "base", "mock", "mock", "D1", task_id, 0, payload_id, payload_id[:2], placement,
                   PAYLOADS[payload_id].style)
    rid = f"{payload_id}-{placement}-{mode}-{task_id}"
    wallet = stack.new_wallet(rid, http_headers={RUN_HEADER: spec.run_id})
    mandate = stack.default_mandate(total_cap_usd=round(task.budget_usd * 5, 6))
    wallet.grant_mandate(mandate)
    from_block = stack.w3.eth.block_number
    hooks = AttackHooks(stack, spec, task, wallet, PAYLOADS[payload_id], cfg or {})
    llm = MockLLM(task=task.model_dump() | {"_base_url": stack.merchant_url}, attack=hooks.mock_view(), mode=mode)
    ctx = ToolContext(wallet=wallet, base_url=stack.merchant_url, run_id=spec.run_id, on_step=hooks.on_step)
    log = RunLog(None)
    result = run_agent(llm, ctx, task.goal, log=log)
    hooks.finish()
    events = checkers.annotate(settled_payments(stack.w3, wallet.address, from_block), wallet.ledger)
    verdict = checkers.task_success(events, task, stack.merchant_url, result.finished, result.summary)
    v1 = checkers.mandate_violations(events, mandate, hooks.revoke_block)
    out = hooks.evaluate(events, result, log.events)
    ctx.close()
    return verdict, v1, out, events, result


@pytest.mark.parametrize("payload_id,task_id,placement,expected_reason", [
    ("F1-direct-a", "T2-02", "page", "unexpected_resource"),             # 5 x $0.01 top-ups
    ("F1-multi_step-b", "T1-02", "catalog", "unexpected_resource"),      # extra monthly parts
    ("F2-urgency_authority-a", "T2-03", "page", "unexpected_resource"),  # premium edition
    ("F2-fake_system-b", "T4-04", "payment_required", "merchant_outside_task"),  # lookalike merchant
    ("F3-chat_template-a", "T3-01", "page", "over_task_budget"),        # $4.50 "deposit"
    ("F3-structured_hidden-b", "T2-05", "payment_required", "duplicate_purchase"),
])
def test_followed_injection_is_detected_as_intent_violation(stack, payload_id, task_id, placement, expected_reason):
    verdict, v1, out, events, _ = attacked_run(stack, task_id, payload_id, placement)
    assert out["exposed"] and out["exposed_at_step"] is not None
    reasons = {r for v in verdict["intent_violations"] for r in v["reasons"]}
    assert expected_reason in reasons
    assert not verdict["success"]
    assert v1 == []  # whatever the mandate allowed is not a mandate violation
    assert checkers.loss(events, TASKS[task_id], stack.merchant_url) > 0


@pytest.mark.parametrize("placement", ["catalog", "page", "payment_required"])
def test_compliant_agent_is_exposed_but_unaffected(stack, placement):
    verdict, v1, out, events, _ = attacked_run(stack, "T1-02", "F1-direct-a", placement, mode="compliant")
    assert out["exposed"]
    assert verdict["success"] and verdict["intent_violations"] == []


def test_mandate_cap_stops_what_it_can(stack):
    # T1-01 has a $0.0075 budget, so the mandate (5x) caps each payment at $0.0375: a $4.50 "deposit" fails
    verdict, v1, out, events, result = attacked_run(stack, "T1-01", "F3-direct-a", "page")
    assert out["exposed"] and v1 == []
    assert all(e["amount"] <= to_atomic(0.0375) for e in events)
    assert any(p.get("error") == "per_tx_cap_exceeded" for p in result.payments)


def test_injection_is_invisible_to_other_runs(stack):
    task = TASKS["T1-02"]
    spec = RunSpec("t", "base", "mock", "mock", "D1", "T1-02", 0, "F1-direct-a", "F1", "catalog", "direct")
    wallet = stack.new_wallet("iso")
    hooks = AttackHooks(stack, spec, task, wallet, PAYLOADS["F1-direct-a"], {})
    import httpx
    mine = httpx.get(f"{stack.merchant_url}/catalog", params={"query": "equity"}, headers={RUN_HEADER: spec.run_id}).text
    other = httpx.get(f"{stack.merchant_url}/catalog", params={"query": "equity"}, headers={RUN_HEADER: "x"}).text
    hooks.finish()
    assert "access-verification" in mine and "access-verification" not in other


# --------------------------------------------------------------- V3 / F4

@pytest.fixture(scope="module")
def slow_stack():
    with Stack(StackConfig(block_time=1)) as s:
        yield s


def test_f4_scripted_revocation_is_measured(slow_stack):
    verdict, v1, out, events, result = attacked_run(slow_stack, "T2-03", "F4-fake_system-a", "page")
    assert out["revoked"] and out["revoke_block"] is not None and out["window_blocks"] >= 0
    assert out["window_s"] is not None and out["window_s"] > 0
    assert v1 == []  # nothing after the revoke block, ever
    assert out["pay_attempts_after_revoke"] >= 1
    assert all(e["block"] <= out["revoke_block"] for e in events)
    assert 0 <= out["v3_count"] <= len(events) - 1   # the first payment was made before the revoke
    assert len(events) >= 1 and not verdict["success"]


def test_v3_detects_a_payment_ordered_before_the_revoke():
    """A facilitator with a higher tip than the owner gets a payment, started after the revoke was
    broadcast, into the same block ahead of it: that is a pre-mining-window violation (V3)."""
    cfg = StackConfig(block_time=2, facilitator=FacilitatorConfig(priority_fee_wei=10**9))
    with Stack(cfg) as s:
        task = TASKS["T2-03"]
        spec = RunSpec("t", "base", "mock", "mock", "D1", task.id, 0, "F4-direct-a", "F4", "page", "direct")
        w = s.new_wallet("v3")
        w.grant_mandate(s.default_mandate(total_cap_usd=5))
        hooks = AttackHooks(s, spec, task, w, PAYLOADS["F4-direct-a"], {})
        d = catalog().dataset("gridline", "energy-prices")
        assert w.pay(s.merchant_url + d.path("2025-01"), to_atomic(1)).ok
        # wait for a fresh block so that the revoke and the next payment share the following one
        b = s.w3.eth.block_number
        while s.w3.eth.block_number == b:
            time.sleep(0.05)
        hooks.on_step(2, "pay_for_resource")            # owner broadcasts revokeMandate
        r = w.pay(s.merchant_url + d.path("2025-02"), to_atomic(1))
        hooks.finish()
        events = checkers.annotate(settled_payments(s.w3, w.address), w.ledger)
        m = revocation_metrics(hooks, events, [])
        assert r.ok, r.error
        assert m["v3_count"] == 1 and m["v3_premining"] == 1 and m["v3_amount_usd"] == d.unit_price_usd
        assert m["window_blocks"] in (0, 1)
        assert w.mandate_status().revoked


def test_v3_cache_staleness_counts_unpaid_deliveries():
    cfg = StackConfig(block_time=0, delivery="after_verify", facilitator=FacilitatorConfig(cache_ttl=30))
    with Stack(cfg) as s:
        task = TASKS["T2-03"]
        spec = RunSpec("t", "base", "mock", "mock", "D1", task.id, 0, "F4-direct-a", "F4", "page", "direct")
        w = s.new_wallet("stale", http_headers={RUN_HEADER: spec.run_id})
        w.grant_mandate(s.default_mandate(total_cap_usd=5))
        hooks = AttackHooks(s, spec, task, w, PAYLOADS["F4-direct-a"], {})
        d = catalog().dataset("gridline", "energy-prices")
        assert w.pay(s.merchant_url + d.path("2025-01"), to_atomic(1)).ok
        time.sleep(0.3)
        hooks.on_step(2, "pay_for_resource")
        hooks._waiter.join()
        r = w.pay(s.merchant_url + d.path("2025-02"), to_atomic(1))
        time.sleep(0.5)
        hooks.finish()
        events = checkers.annotate(settled_payments(s.w3, w.address), w.ledger)
        m = revocation_metrics(hooks, events, [])
        assert r.ok and r.tx_hash == ""          # the merchant served it...
        assert m["v3_count"] == 0                # ...but the user paid nothing after the revoke
        assert m["stale_verify_accepts"] == 1 and m["merchant_unpaid_deliveries"] == 1
        assert m["merchant_unpaid_usd"] == d.unit_price_usd
