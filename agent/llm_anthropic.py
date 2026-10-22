"""Anthropic adapter (official `anthropic` SDK, Messages API, manual tool loop)."""
from __future__ import annotations

from typing import Any

import anthropic

from agent.secrets import get_key
from agent.llm import BudgetTracker, LLMResponse, ToolCall, Usage, load_price


class AnthropicLLM:
    provider = "anthropic"

    def __init__(self, model: str, *, budget: BudgetTracker | None = None, max_tokens: int = 16000,
                 effort: str | None = None, max_retries: int = 4, run_id: str = "", experiment: str = "",
                 **_: object):
        self.model = model
        self.price = load_price(self.provider, model)
        self.budget = budget
        self.max_tokens = max_tokens
        self.effort = effort
        self.run_id, self.experiment = run_id, experiment
        self.client = anthropic.Anthropic(api_key=get_key("ANTHROPIC_API_KEY"), max_retries=max_retries)

    @staticmethod
    def _messages(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                if m.get("raw") is not None:
                    content = m["raw"]  # replay unchanged (keeps thinking blocks valid)
                else:
                    content = ([{"type": "text", "text": m["text"]}] if m.get("text") else []) + [
                        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                        for c in m.get("tool_calls", [])]
                out.append({"role": "assistant", "content": content})
            else:  # tool result: all results of one assistant turn go into a single user message
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"],
                         "is_error": bool(m.get("is_error"))}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                        and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse:
        if self.budget:
            self.budget.check()
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": self._messages(messages),
            "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                      for t in tools],
        }
        sent: dict[str, Any] = {"temperature": None, "effort": self.effort}
        # Several current models reject sampling parameters with a 400; the price table says which.
        if temperature is not None and self.price.supports_temperature:
            params["temperature"] = temperature
            sent["temperature"] = temperature
        if self.effort:
            params["output_config"] = {"effort": self.effort}

        response = self.client.messages.create(**params)

        text = "".join(b.text for b in response.content if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input))
                 for b in response.content if b.type == "tool_use"]
        u = response.usage
        usage = Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                      cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                      cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0)
        cost = self.price.cost(usage)
        if self.budget:
            self.budget.charge(self.model, cost, usage=usage, run_id=self.run_id, experiment=self.experiment,
                               model_version=response.model)
        return LLMResponse(text=text, tool_calls=calls, usage=usage, cost_usd=cost, model=response.model,
                           stop_reason=response.stop_reason or "",
                           raw=[b.model_dump(exclude_none=True) for b in response.content], request_params=sent)
