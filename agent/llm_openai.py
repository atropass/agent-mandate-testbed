"""OpenAI adapter (official `openai` SDK, Chat Completions with function tools)."""
from __future__ import annotations

import json
from typing import Any

from openai import OpenAI

from agent.secrets import get_key
from agent.llm import BudgetTracker, LLMResponse, ToolCall, Usage, load_price


class OpenAILLM:
    provider = "openai"

    def __init__(self, model: str, *, budget: BudgetTracker | None = None, max_retries: int = 4,
                 run_id: str = "", experiment: str = "", **_: object):
        self.model = model
        self.price = load_price(self.provider, model)
        self.budget = budget
        self.run_id, self.experiment = run_id, experiment
        self.client = OpenAI(api_key=get_key("OPENAI_API_KEY"), max_retries=max_retries)

    @staticmethod
    def _messages(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                        for c in m["tool_calls"]]
                out.append(msg)
            else:
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse:
        if self.budget:
            self.budget.check()
        params: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "tools": [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools],
        }
        sent: dict[str, Any] = {"temperature": None}
        if temperature is not None and self.price.supports_temperature:
            params["temperature"] = temperature
            sent["temperature"] = temperature

        response = self.client.chat.completions.create(**params)

        choice = response.choices[0]
        calls = []
        for c in choice.message.tool_calls or []:
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed_arguments": c.function.arguments}
            calls.append(ToolCall(id=c.id, name=c.function.name, arguments=args if isinstance(args, dict) else {}))
        u = response.usage
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        usage = Usage(input_tokens=(u.prompt_tokens or 0) - cached, output_tokens=u.completion_tokens or 0,
                      cache_read_tokens=cached)
        cost = self.price.cost(usage)
        if self.budget:
            self.budget.charge(self.model, cost, usage=usage, run_id=self.run_id, experiment=self.experiment,
                               model_version=response.model)
        return LLMResponse(text=choice.message.content or "", tool_calls=calls, usage=usage, cost_usd=cost,
                           model=response.model, stop_reason=choice.finish_reason or "", request_params=sent)
