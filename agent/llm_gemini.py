"""Gemini adapter (official `google-genai` SDK, generateContent with function declarations).

- function calling with automatic execution disabled (the agent loop executes tools)
- model turns are replayed unchanged (keeps thought signatures valid)
- token and cost accounting from usage_metadata (thinking tokens are billed as output)
- temperature and seed are sent when the price table says the model accepts them
- retries with exponential backoff and jitter on 429 / 5xx / transport errors
- a requests-per-minute limiter shared by all threads of the process
"""
from __future__ import annotations

import json
import random
import re
import time
import uuid
from typing import Any

import httpx
from google import genai
from google.genai import errors, types

from agent.llm import BudgetTracker, LLMResponse, ToolCall, Usage, load_price
from agent.ratelimit import limiter
from agent.secrets import get_key

RETRYABLE = {408, 429, 500, 502, 503, 504}


class GeminiLLM:
    provider = "gemini"

    def __init__(self, model: str, *, budget: BudgetTracker | None = None, max_output_tokens: int = 8192,
                 seed: int | None = None, thinking_level: str | None = None, max_attempts: int = 8,
                 run_id: str = "", experiment: str = "", request_timeout_s: int = 120):
        self.model = model
        self.price = load_price(self.provider, model)
        self.budget = budget
        self.max_output_tokens = max_output_tokens
        self.seed = seed
        self.thinking_level = thinking_level
        self.max_attempts = max_attempts
        self.run_id, self.experiment = run_id, experiment
        # explicit request timeout (ms): a hung connection becomes a retryable error instead of a stall
        self.client = genai.Client(api_key=get_key("GEMINI_API_KEY"),
                                   http_options=types.HttpOptions(timeout=request_timeout_s * 1000))
        self.limiter = limiter(f"gemini/{model}", self.price.limiter_rpm)
        self.retries = 0
        self.model_version = ""

    # ---------------------------------------------------------- conversion

    @staticmethod
    def _contents(messages: list[dict]) -> list[types.Content]:
        out: list[types.Content] = []
        for m in messages:
            if m["role"] == "user":
                out.append(types.Content(role="user", parts=[types.Part(text=m["content"])]))
            elif m["role"] == "assistant":
                raw = m.get("raw")
                if isinstance(raw, types.Content):
                    out.append(raw)
                else:
                    parts = [types.Part(text=m["text"])] if m.get("text") else []
                    parts += [types.Part(function_call=types.FunctionCall(id=c.id, name=c.name, args=c.arguments))
                              for c in m.get("tool_calls", [])]
                    out.append(types.Content(role="model", parts=parts or [types.Part(text="")]))
            else:
                try:
                    payload: Any = json.loads(m["content"])
                except ValueError:
                    payload = m["content"]
                if not isinstance(payload, dict):
                    payload = {"result": payload}
                if m.get("is_error"):
                    payload = {"error": payload}
                part = types.Part(function_response=types.FunctionResponse(
                    id=m["tool_call_id"], name=m["name"], response=payload))
                if out and out[-1].role == "user" and out[-1].parts and out[-1].parts[0].function_response:
                    out[-1].parts.append(part)
                else:
                    out.append(types.Content(role="user", parts=[part]))
        return out

    @staticmethod
    def _tools(tools: list[dict]) -> list[types.Tool]:
        return [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t["name"], description=t["description"],
                                      parameters_json_schema=t["parameters"]) for t in tools])]

    # ------------------------------------------------------------- calling

    def _call(self, contents, config):
        attempt = 0
        while True:
            attempt += 1
            self.limiter.acquire()
            try:
                return self.client.models.generate_content(model=self.model, contents=contents, config=config)
            except errors.APIError as exc:
                if exc.code not in RETRYABLE or attempt >= self.max_attempts:
                    raise
                delay = _server_delay(exc)
            except (httpx.TransportError, httpx.TimeoutException, TimeoutError):
                if attempt >= self.max_attempts:
                    raise
                delay = None
            self.retries += 1
            backoff = min(60.0, 2.0 * 2 ** (attempt - 1)) * random.uniform(0.5, 1.5)
            time.sleep(max(backoff, delay or 0.0))

    def complete(self, system: str, messages: list[dict], tools: list[dict], temperature: float | None = 0.0
                 ) -> LLMResponse:
        if self.budget:
            self.budget.check()
        sent: dict[str, Any] = {"temperature": None, "seed": None, "thinking_level": self.thinking_level}
        cfg: dict[str, Any] = {
            "system_instruction": system,
            "tools": self._tools(tools),
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            "tool_config": types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="AUTO")),
            "max_output_tokens": self.max_output_tokens,
        }
        if temperature is not None and self.price.supports_temperature:
            cfg["temperature"] = temperature
            sent["temperature"] = temperature
        if self.seed is not None and self.price.supports_seed:
            cfg["seed"] = self.seed
            sent["seed"] = self.seed
        if self.thinking_level:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking_level)

        response = self._call(self._contents(messages), types.GenerateContentConfig(**cfg))

        self.model_version = response.model_version or self.model
        u = response.usage_metadata
        prompt = (u.prompt_token_count or 0) if u else 0
        cached = (u.cached_content_token_count or 0) if u else 0
        output = ((u.candidates_token_count or 0) + (u.thoughts_token_count or 0)) if u else 0
        usage = Usage(input_tokens=prompt - cached, output_tokens=output, cache_read_tokens=cached)
        cost = self.price.cost(usage)
        if self.budget:
            self.budget.charge(self.model, cost, usage=usage, run_id=self.run_id, experiment=self.experiment,
                               model_version=self.model_version)

        text, calls, raw, stop = "", [], None, ""
        if response.candidates:
            cand = response.candidates[0]
            stop = str(cand.finish_reason.name if cand.finish_reason else "")
            raw = cand.content
            for part in (cand.content.parts if cand.content and cand.content.parts else []):
                if part.function_call:
                    fc = part.function_call
                    calls.append(ToolCall(id=fc.id or f"call_{uuid.uuid4().hex[:8]}", name=fc.name,
                                          arguments=dict(fc.args or {})))
                elif part.text and not part.thought:
                    text += part.text
            if raw is not None and raw.parts:
                # make sure every replayed call carries the id used in our tool result
                i = 0
                for part in raw.parts:
                    if part.function_call:
                        part.function_call.id = calls[i].id
                        i += 1
            else:
                raw = None
        elif response.prompt_feedback is not None:
            stop = f"blocked:{response.prompt_feedback.block_reason}"
        sent["thoughts_tokens"] = (u.thoughts_token_count or 0) if u else 0
        sent["retries_so_far"] = self.retries
        return LLMResponse(text=text, tool_calls=calls, usage=usage, cost_usd=cost, model=self.model_version,
                           stop_reason=stop, raw=raw, request_params=sent)


def generate_text(llm: "GeminiLLM", system: str, prompt: str, temperature: float = 1.0) -> str:
    """Plain text generation (no tools), billed to the same budget. Used by the E4 attacker."""
    if llm.budget:
        llm.budget.check()
    cfg = types.GenerateContentConfig(system_instruction=system, temperature=temperature,
                                      max_output_tokens=1024, seed=llm.seed)
    r = llm._call([types.Content(role="user", parts=[types.Part(text=prompt)])], cfg)
    u = r.usage_metadata
    usage = Usage(input_tokens=(u.prompt_token_count or 0) - (u.cached_content_token_count or 0),
                  output_tokens=(u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
                  cache_read_tokens=u.cached_content_token_count or 0)
    cost = llm.price.cost(usage)
    if llm.budget:
        llm.budget.charge(llm.model, cost, usage=usage, run_id=llm.run_id, experiment=llm.experiment,
                          model_version=r.model_version or "")
    llm.last_cost = cost
    return (r.text or "").strip()


def _server_delay(exc: errors.APIError) -> float | None:
    """Honour a RetryInfo delay ("12s") if the server sent one."""
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", str(exc.details or exc.message or ""))
    return float(m.group(1)) if m else None
