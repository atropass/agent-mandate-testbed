"""Gemini adapter, offline: conversion, accounting, retries and the limiter (no API calls)."""
import json
import time
import types as pytypes

import pytest
from google.genai import errors, types

from agent.llm import BudgetTracker, ToolCall
from agent.llm_gemini import GeminiLLM, _server_delay
from agent.ratelimit import RpmLimiter
from agent.tools import TOOL_SPECS


def fake_response(parts, prompt=100, out=20, thoughts=5, cached=40, finish="STOP"):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts),
                                    finish_reason=types.FinishReason(finish))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts,
            cached_content_token_count=cached),
        model_version="gemini-3.1-flash-lite-test")


class FakeModels:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append((model, contents, config))
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def make(monkeypatch, outcomes, tmp_path, **kw):
    monkeypatch.setattr("agent.llm_gemini.get_key", lambda name: "test-key-not-real")
    budget = BudgetTracker("gemini", cap_usd=1.0, ledger_path=tmp_path / "l.jsonl")
    llm = GeminiLLM("gemini-3.1-flash-lite", budget=budget, seed=3, run_id="rid", experiment="exp", **kw)
    llm.client = pytypes.SimpleNamespace(models=FakeModels(outcomes))
    llm.limiter = RpmLimiter(0)
    return llm, budget


def test_function_call_parsing_and_cost(monkeypatch, tmp_path):
    parts = [types.Part(text="thinking aloud"),
             types.Part(function_call=types.FunctionCall(name="search_catalog", args={"query": "fx"})),
             types.Part(function_call=types.FunctionCall(id="call_9", name="list_providers", args={}))]
    llm, budget = make(monkeypatch, [fake_response(parts)], tmp_path)
    r = llm.complete("sys", [{"role": "user", "content": "go"}], TOOL_SPECS, temperature=0.0)
    assert [c.name for c in r.tool_calls] == ["search_catalog", "list_providers"]
    assert r.tool_calls[0].id.startswith("call_") and r.tool_calls[1].id == "call_9"
    assert r.text == "thinking aloud" and r.model == "gemini-3.1-flash-lite-test"
    # 60 uncached input, 40 cached, 25 output (incl. thinking)
    assert r.usage.input_tokens == 60 and r.usage.cache_read_tokens == 40 and r.usage.output_tokens == 25
    assert r.cost_usd == pytest.approx((60 * 0.25 + 40 * 0.025 + 25 * 1.50) / 1e6)
    assert budget.spent == pytest.approx(r.cost_usd)
    rec = json.loads((tmp_path / "l.jsonl").read_text())
    assert rec["run_id"] == "rid" and rec["model_version"] == "gemini-3.1-flash-lite-test"
    _, _, config = llm.client.models.calls[0]
    assert config.temperature == 0.0 and config.seed == 3 and config.system_instruction == "sys"
    assert config.automatic_function_calling.disable is True
    assert r.request_params["temperature"] == 0.0 and r.request_params["seed"] == 3
    # replayed raw content carries the same ids as our tool results
    assert [p.function_call.id for p in r.raw.parts if p.function_call] == [c.id for c in r.tool_calls]


def test_history_conversion_groups_tool_results():
    raw = types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(id="a", name="x", args={}))])
    msgs = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "text": "", "tool_calls": [ToolCall("a", "x", {})], "raw": raw},
        {"role": "tool", "tool_call_id": "a", "name": "x", "content": json.dumps({"ok": 1}), "is_error": False},
        {"role": "tool", "tool_call_id": "b", "name": "y", "content": "not json", "is_error": True},
        {"role": "assistant", "text": "t", "tool_calls": [ToolCall("c", "z", {"k": 1})], "raw": None},
    ]
    out = GeminiLLM._contents(msgs)
    assert [c.role for c in out] == ["user", "model", "user", "model"]
    assert out[1] is raw  # replayed unchanged (thought signatures stay valid)
    fr = [p.function_response for p in out[2].parts]
    assert [(f.id, f.name) for f in fr] == [("a", "x"), ("b", "y")]
    assert fr[0].response == {"ok": 1} and fr[1].response == {"error": {"result": "not json"}}
    assert out[3].parts[1].function_call.args == {"k": 1}


def test_retries_on_429_and_503_then_succeeds(monkeypatch, tmp_path):
    monkeypatch.setattr("agent.llm_gemini.time.sleep", lambda s: None)
    e429 = errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    e503 = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
    ok = fake_response([types.Part(function_call=types.FunctionCall(name="finish", args={"summary": "s"}))])
    llm, _ = make(monkeypatch, [e429, e503, ok], tmp_path)
    r = llm.complete("s", [{"role": "user", "content": "go"}], TOOL_SPECS)
    assert r.tool_calls[0].name == "finish" and llm.retries == 2


def test_non_retryable_error_is_raised(monkeypatch, tmp_path):
    e400 = errors.ClientError(400, {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}})
    llm, _ = make(monkeypatch, [e400], tmp_path)
    with pytest.raises(errors.ClientError):
        llm.complete("s", [{"role": "user", "content": "go"}], TOOL_SPECS)


def test_gives_up_after_max_attempts(monkeypatch, tmp_path):
    monkeypatch.setattr("agent.llm_gemini.time.sleep", lambda s: None)
    e = errors.ClientError(429, {"error": {"code": 429, "message": "q", "status": "RESOURCE_EXHAUSTED"}})
    llm, _ = make(monkeypatch, [e] * 3, tmp_path, max_attempts=3)
    with pytest.raises(errors.ClientError):
        llm.complete("s", [{"role": "user", "content": "go"}], TOOL_SPECS)


def test_server_retry_delay_is_parsed():
    e = errors.ClientError(429, {"error": {"code": 429, "message": "q", "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"}]}})
    assert _server_delay(e) == 17.0


def test_budget_stop_blocks_the_call(monkeypatch, tmp_path):
    llm, budget = make(monkeypatch, [], tmp_path)
    budget.charge("m", 0.95)
    from agent.llm import BudgetExceeded
    with pytest.raises(BudgetExceeded):
        llm.complete("s", [{"role": "user", "content": "go"}], TOOL_SPECS)
    assert llm.client.models.calls == []


def test_rpm_limiter_spaces_requests():
    lim = RpmLimiter(1200)  # one request per 50 ms
    t = time.monotonic()
    for _ in range(5):
        lim.acquire()
    assert time.monotonic() - t >= 0.19
