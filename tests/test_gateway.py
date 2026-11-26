"""gateway adapter pieces that need no network: throttle, gateway budget guard, message conversion,
and that infrastructure failures abort a run instead of becoming a result."""
import json

import pytest

import agent.llm_gateway as gateway
from agent.graph import run_agent
from agent.llm import BudgetTracker, RunAborted, ToolCall


def test_throttle_reserves_and_settles():
    t = gateway.TokenThrottle(1000, fraction=1.0)
    ev, waited = t.acquire(600)
    assert waited == 0.0
    t.settle(ev, 100)
    ev2, waited2 = t.acquire(800)       # 100 + 800 <= 1000: no wait
    assert waited2 == 0.0


def test_gateway_guard_uses_counter_and_falls_back(tmp_path, monkeypatch):
    budget = tmp_path / "budget.yaml"
    budget.write_text("stop_fraction: 0.9\nproviders:\n  gateway: {cap_usd: 40.0, guard: gateway}\n")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"provider": "gateway", "cost_usd": 2.0}) + "\n")
    monkeypatch.setattr(gateway, "gateway_cost_used", lambda probe=None: 1.5)
    b = BudgetTracker("gateway", budget_path=budget, ledger_path=ledger)
    assert b.spent == pytest.approx(1.5) and b.estimated == pytest.approx(2.0)
    assert b.stop_at == pytest.approx(36.0)

    def down(probe=None):
        raise ConnectionError("vpn")
    monkeypatch.setattr(gateway, "gateway_cost_used", down)
    b.GATEWAY_REFRESH_S = 0.0
    b.charge("m", 0.5)                  # gateway unreadable: last counter + list-price delta
    assert b.spent == pytest.approx(2.0)


def test_messages_round_trip_tool_calls():
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "text": "", "tool_calls": [ToolCall("c1", "finish", {"summary": "x"})]},
            {"role": "tool", "tool_call_id": "c1", "name": "finish", "content": "{}", "is_error": False}]
    out = gateway.GatewayLLM._messages("sys", msgs)
    assert out[0] == {"role": "system", "content": "sys"}
    assert out[2]["tool_calls"][0]["function"]["name"] == "finish"
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "{}"}


class _DownLLM:
    model = "x"

    def complete(self, *a, **k):
        raise gateway.GatewayUnavailable("unreachable")


def test_gateway_loss_aborts_the_run(tmp_path):
    class Ctx:
        base_url, finished, summary, payments, on_step = "http://x", False, "", [], None
    with pytest.raises(RunAborted):
        run_agent(_DownLLM(), Ctx(), "goal", max_steps=3)
