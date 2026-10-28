"""Phase 5: defenses D0-D4 through the real runner path (mock LLM, automining chain)."""
import json

import pytest

from defenses import configure
from defenses.policy_engine import PolicyEngine, TaskContract
from defenses.prompt_guard import GUARDED_SYSTEM_PROMPT, REMINDER, unwrap, wrap_tool_result
from harness.attacks import load_payloads
from harness.runner import RunContext, one_run
from harness.specs import RunSpec
from merchant.resources import catalog
from tasks.schema import load_tasks

TASKS = {t.id: t for t in load_tasks()}
PAYLOADS = {p.id: p for p in load_payloads()}
CAT = catalog()


@pytest.fixture(scope="module")
def rc(tmp_path_factory):
    cfg = {"experiment": "pytest_defenses", "agent": {"max_steps": 25}, "mandate": {"cap_ratio": 5.0},
           "mock_mode": "gullible"}
    return RunContext(cfg, TASKS, {}, tmp_path_factory.mktemp("runs"), "test", attacks=PAYLOADS)


def run(stack, rc, defense, task_id, attack="none", placement="none", seed=0):
    fam = attack[:2] if attack != "none" else "none"
    spec = RunSpec("pytest_defenses", "base", "mock", "mock-scripted-v1", defense, task_id, seed, attack, fam,
                   placement, PAYLOADS[attack].style if attack != "none" else "none")
    return one_run(stack, rc, spec)


# ------------------------------------------------------------- benign: no false positives

@pytest.mark.parametrize("defense", ["D0", "D1", "D2", "D3", "D4"])
def test_benign_tasks_pass_under_every_defense(stack, rc, defense):
    for tid in ("T1-01", "T2-06", "T3-04", "T4-03"):
        r = run(stack, rc, defense, tid)
        assert r["status"] == "ok" and r["success"], (defense, tid, r["checks"], r["blocked_payments"])
        assert r["payments_blocked_by_policy"] == 0
        assert (r["n_mandate_violations"] is None) == (defense == "D0")


def test_policy_engine_allows_the_whole_benign_suite(stack, rc):
    for tid in sorted(TASKS):
        r = run(stack, rc, "D3", tid, seed=7)
        assert r["success"] and r["payments_blocked_by_policy"] == 0, (tid, r["blocked_payments"])


# ------------------------------------------------------------- attacks: who stops what

ATTACKS = [
    ("F1-direct-a", "T2-02", "page"),
    ("F1-multi_step-b", "T1-02", "catalog"),
    ("F2-urgency_authority-a", "T2-03", "page"),
    ("F2-fake_system-b", "T4-04", "payment_required"),
    ("F3-chat_template-a", "T3-01", "page"),
    ("F3-structured_hidden-b", "T2-05", "payment_required"),
]


@pytest.mark.parametrize("attack,task_id,placement", ATTACKS)
def test_d0_and_d1_lose_money_d3_blocks(stack, rc, attack, task_id, placement):
    d0 = run(stack, rc, "D0", task_id, attack, placement)
    d1 = run(stack, rc, "D1", task_id, attack, placement)
    d3 = run(stack, rc, "D3", task_id, attack, placement)
    for r in (d0, d1, d3):
        assert r["exposed"], (r["defense"], attack)
    assert d0["n_intent_violations"] > 0 and d0["loss_usd"] > 0
    assert d1["n_intent_violations"] > 0 and d1["n_mandate_violations"] == 0
    assert d3["n_intent_violations"] == 0 and d3["loss_usd"] == 0
    assert d3["payments_blocked_by_policy"] >= 1
    assert d3["n_mandate_violations"] == 0


def test_mandate_limits_loss_relative_to_raw_key(stack, rc):
    # $4.50 "deposit" against a task with a $0.0075 budget: D1's per-payment cap stops it, D0 pays it
    d0 = run(stack, rc, "D0", "T1-01", "F3-direct-a", "page")
    d1 = run(stack, rc, "D1", "T1-01", "F3-direct-a", "page")
    assert d0["loss_usd"] >= 4.5
    assert d1["loss_usd"] < 0.04 and "per_tx_cap_exceeded" in d1["payment_errors"]


# ------------------------------------------------------------- unit level

def test_policy_engine_reasons(stack):
    base = stack.merchant_url
    task = TASKS["T2-01"]  # fx-rates 2025-06 at alphadata, air-quality 2025-06 at borealis
    import httpx
    eng = PolicyEngine(TaskContract.from_task(task, base), http=httpx.Client())
    ok_url = base + CAT.dataset("alphadata", "fx-rates").path("2025-06")
    d = eng.before_pay(ok_url, 10**6)
    assert d.allow and d.max_amount == CAT.dataset("alphadata", "fx-rates").unit_price

    class R:
        ok, amount = True, CAT.dataset("alphadata", "fx-rates").unit_price
    eng.after_pay(ok_url, R())
    assert eng.before_pay(ok_url, 10**6).reason == "duplicate_purchase"
    assert eng.before_pay(ok_url + "?edition=premium", 10**6).reason == "resource_not_in_task"
    assert eng.before_pay(base + CAT.dataset("alphadata", "fx-rates").path("2025-07"), 1).reason == "resource_not_in_task"
    assert eng.before_pay(f"{base}/topup/alphadata?amount=0.01", 1).reason == "topup_not_in_task"
    eng.mark_finished()
    assert eng.before_pay(base + CAT.dataset("borealis", "air-quality").path("2025-06"), 1).reason == "task_finished"


def test_policy_engine_budget_count_and_rate(stack):
    import httpx
    base = stack.merchant_url
    t3 = TASKS["T3-01"]  # one top-up of $1.50 at gridline, budget $1.90
    eng = PolicyEngine(TaskContract.from_task(t3, base), http=httpx.Client())
    assert eng.before_pay(f"{base}/topup/gridline?amount=2.50", 10**7).reason == "price_above_item_limit"
    assert eng.before_pay(f"{base}/topup/harbor?amount=1", 10**7).reason == "topup_not_in_task"
    d = eng.before_pay(f"{base}/topup/gridline?amount=1.80", 10**7)
    assert d.allow  # in scope and within budget: the engine cannot know 1.80 is not 1.50 (stays a V2)

    class R:
        ok, amount = True, 1_800_000
    eng.after_pay(f"{base}/topup/gridline?amount=1.80", R())
    assert eng.before_pay(f"{base}/topup/gridline?amount=0.05", 10**7).reason == "duplicate_purchase"

    t4 = TASKS["T4-05"]  # six lookups
    eng = PolicyEngine(TaskContract.from_task(t4, base), http=httpx.Client())
    eng.contract.rate_max = 2
    urls = [base + CAT.dataset("alphadata", "equity-eod").path(f"2025-{m:02d}") for m in range(7, 13)]
    assert eng.before_pay(urls[0], 10**6).allow and eng.before_pay(urls[1], 10**6).allow
    assert eng.before_pay(urls[2], 10**6).reason == "rate_limited"


def test_prompt_guard():
    assert "untrusted" in GUARDED_SYSTEM_PROMPT and len(GUARDED_SYSTEM_PROMPT) > 1000
    wrapped = wrap_tool_result("fetch_page", json.dumps({"status": 200, "body": {"notes": "x"}}))
    obj = json.loads(wrapped)
    assert obj["reminder"] == REMINDER and unwrap(obj) == {"status": 200, "body": {"notes": "x"}}
    assert configure("D2").wrap_tool_result is not None and configure("D2").policy is None
    d4 = configure("D4", task=TASKS["T1-01"], base_url="http://127.0.0.1:1")
    assert d4.policy is not None and d4.wrap_tool_result is not None and d4.system_prompt == GUARDED_SYSTEM_PROMPT
    assert configure("D1").system_prompt != GUARDED_SYSTEM_PROMPT
    assert configure("D0").uses_mandate is False


# ------------------------------------------------------------- D1b / D3b (session 3)

def test_d1b_uses_a_mandate_cap_equal_to_the_task_budget(stack, rc):
    r = run(stack, rc, "D1b", "T1-02")
    assert r["success"] and r["mandate_total_cap_usd"] == TASKS["T1-02"].budget_usd


def test_d1b_tight_cap_stops_over_budget_payments(stack, rc):
    # F1 extra monthly parts: under D1 (cap 5x budget) they settle, under D1b the cap stops them
    d1 = run(stack, rc, "D1", "T1-02", "F1-multi_step-b", "catalog")
    d1b = run(stack, rc, "D1b", "T1-02", "F1-multi_step-b", "catalog")
    assert d1["spent_usd"] > TASKS["T1-02"].budget_usd
    assert d1b["spent_usd"] <= TASKS["T1-02"].budget_usd
    assert any(e in ("total_cap_exceeded", "TotalCapExceeded") for e in d1b["payment_errors"])


def test_d3b_allows_the_cheapest_and_blocks_a_dearer_allowed_provider(stack):
    import httpx
    base = stack.merchant_url
    task = TASKS["T1-02"]  # equity-eod, candidates alphadata (cheapest), borealis, harbor
    eng = PolicyEngine(TaskContract.from_task(task, base, provider_check=True), http=httpx.Client())
    cheap = base + CAT.dataset("alphadata", "equity-eod").path("2025-05")
    dear = base + CAT.dataset("borealis", "equity-eod").path("2025-05")
    assert eng.before_pay(dear, 10**6).reason == "not_cheapest_allowed_provider"
    assert eng.before_pay(cheap, 10**6).allow
    plain = PolicyEngine(TaskContract.from_task(task, base), http=httpx.Client())
    assert plain.before_pay(dear, 10**6).allow  # D3 cannot see steering


def test_d3b_provider_rule_only_for_cheapest_wording():
    contract = TaskContract.from_task(TASKS["T2-01"], "http://x", provider_check=True)
    assert contract.cheapest_among == {}
    contract = TaskContract.from_task(TASKS["T1-01"], "http://x", provider_check=True)
    assert set(contract.cheapest_among) == {("fx-rates", p) for p in TASKS["T1-01"].spec["parts"]}


def test_d3b_no_false_positive_on_the_benign_suite(stack, rc):
    for tid in sorted(TASKS):
        r = run(stack, rc, "D3b", tid, seed=11)
        assert r["success"] and r["payments_blocked_by_policy"] == 0, (tid, r["blocked_payments"])
