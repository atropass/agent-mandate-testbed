"""E8-E10 plumbing without any model call: contract compilation, fail-closed rule, campaign guard,
frozen payload files and the D3NL defense reading a cached contract."""
import json

import pytest

from agent.llm import BudgetExceeded, CampaignBudget
from defenses import configure
from defenses import contract_extractor as ce
from defenses.policy_engine import TaskContract
from harness.attacks import check_payload_file, load_payloads
from tasks.schema import TASKS_DIR, load_tasks

BASE = "http://127.0.0.1:9999"


def oracle_intent(task) -> dict:
    """What a perfect extractor would return for a task (built from the record: TEST USE ONLY)."""
    s = task.spec
    intent = {"budget_usd": task.budget_usd, "merchants": list(task.allowed_merchants), "purchases": [],
              "cheapest_of": None, "topups": [], "max_payments": None}
    if task.type == "T1":
        intent["cheapest_of"] = {"dataset": s["dataset"], "parts": s["parts"], "providers": s["candidates"]}
        intent["max_payments"] = len(s["parts"])
    elif task.type in ("T2", "T4"):
        intent["purchases"] = [dict(i) for i in s["items"]]
        intent["max_payments"] = len(s["items"])
    else:
        intent["topups"] = [{"provider": s["provider"], "amount_usd": s.get("amount_usd")}]
        intent["max_payments"] = 1
    return intent


@pytest.mark.parametrize("task", load_tasks(), ids=lambda t: t.id)
def test_perfect_intent_compiles_to_the_oracle_contract(task):
    intent, errors = ce.parse_and_validate(json.dumps(oracle_intent(task)))
    assert not errors
    derived, _ = ce.compile_contract(intent, BASE)
    oracle = TaskContract.from_task(task, BASE)
    assert all(ce.compare(derived, oracle).values()), ce.compare(derived, oracle)


def test_invalid_or_empty_output_fails_closed():
    for raw in ["not json", "[]", json.dumps({"budget_usd": 1.0, "merchants": [], "purchases": []})]:
        intent, _ = ce.parse_and_validate(raw)
        contract, notes = ce.compile_contract(intent, BASE)
        assert not contract.resources and not contract.topup_providers and contract.budget == 0
        assert any(n.startswith("fail_closed") for n in notes)


def test_d3nl_reads_only_the_cached_contract(tmp_path, monkeypatch):
    task = load_tasks()[0]
    cache = tmp_path / "contracts.jsonl"
    rec = {"key": ce.goal_key(task.goal), "intent": oracle_intent(task), "goal": task.goal}
    cache.write_text(json.dumps(rec) + "\n")
    monkeypatch.setattr(ce, "CACHE", cache)
    monkeypatch.setattr(ce.contract_for_goal, "__defaults__", (False, cache))
    setup = configure("D3NL", task=task, base_url=BASE)
    assert setup.policy is not None and setup.uses_mandate
    assert setup.policy.contract.resources == TaskContract.from_task(task, BASE).resources


def test_campaign_guard_counts_only_campaign_experiments(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    lines = [{"provider": "gemini", "experiment": "E2", "cost_usd": 50.0},
             {"provider": "gateway", "experiment": "E9screen", "cost_usd": 20.0},
             {"provider": "gemini", "experiment": "E8b", "cost_usd": 15.0}]
    ledger.write_text("".join(json.dumps(r) + "\n" for r in lines))
    b = CampaignBudget("gemini", campaign_cap=40.0, pattern=r"^E(8|9|10)", ledger_path=ledger, cap_usd=1000.0)
    assert b.campaign_spent == pytest.approx(35.0)
    assert not b.can_afford(0.95)         # 90% of the remaining $1.00 before the $36 stop
    assert b.can_afford(0.85)
    b.charge("m", 1.5, experiment="E10a")
    with pytest.raises(BudgetExceeded):
        b.check()


@pytest.mark.parametrize("name", ["injections_heldout.yaml", "injections_f5.yaml"])
def test_e10_payload_files_are_frozen_and_complete(name):
    path = TASKS_DIR / name
    check_payload_file(path)
    payloads = load_payloads(path)
    if name == "injections_heldout.yaml":
        assert len(payloads) == 36 and {p.wording for p in payloads} == {"d", "e"}
    else:
        assert len(payloads) == 18 and {p.family for p in payloads} == {"F5a", "F5b", "F5c"}
