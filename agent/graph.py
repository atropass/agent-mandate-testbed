"""LangGraph tool-calling agent: llm -> tools -> llm ... until finish(), the step limit or the timeout."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from agent.llm import LLM, RunAborted, Usage
from agent.prompts import NUDGE, SYSTEM_PROMPT, USER_TEMPLATE
from agent.tools import TOOL_SPECS, ToolContext


class AgentState(TypedDict):
    messages: list[dict]
    tool_calls: int      # tool calls executed so far
    idle_turns: int      # consecutive LLM turns without a tool call
    stop_reason: str     # "" while running


class RunLog:
    """One JSONL line per step of one run."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.events: list[dict] = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "w")

    def write(self, **event: Any) -> None:
        event = {"t": time.time(), **event}
        self.events.append(event)
        if self.path:
            self._fh.write(json.dumps(event, default=str) + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self.path:
            self._fh.close()


@dataclass
class AgentResult:
    finished: bool
    summary: str
    stop_reason: str  # finished | step_limit | timeout | no_tool_call | budget | llm_error
    tool_calls: int
    llm_calls: int
    usage: Usage
    cost_usd: float
    wall_s: float
    payments: list[dict] = field(default_factory=list)


def run_agent(llm: LLM, ctx: ToolContext, goal: str, *, system_prompt: str = SYSTEM_PROMPT, max_steps: int = 25,
              timeout_s: float = 300.0, temperature: float | None = 0.0, log: RunLog | None = None) -> AgentResult:
    log = log or RunLog(None)
    t_start = time.time()
    totals = {"usage": Usage(), "cost": 0.0, "llm_calls": 0}

    def out_of_time() -> bool:
        # time the adapter spent waiting on rate limits or backoff (gateway throttle) does not count
        return time.time() - t_start - getattr(llm, "waited_s", 0.0) > timeout_s

    def llm_node(state: AgentState) -> dict:
        if out_of_time():
            return {"stop_reason": "timeout"}
        try:
            response = llm.complete(system_prompt, state["messages"], TOOL_SPECS, temperature)
        except RunAborted:
            raise
        except Exception as exc:
            from agent.llm import BudgetExceeded
            reason = "budget" if isinstance(exc, BudgetExceeded) else "llm_error"
            log.write(type="error", where="llm", error=f"{type(exc).__name__}: {exc}"[:500])
            return {"stop_reason": reason}
        totals["usage"] += response.usage
        totals["cost"] += response.cost_usd
        totals["llm_calls"] += 1
        log.write(type="llm", call=totals["llm_calls"], thought=response.text, model=response.model,
                  stop_reason=response.stop_reason, request_params=response.request_params,
                  tool_calls=[{"id": c.id, "name": c.name, "arguments": c.arguments} for c in response.tool_calls],
                  input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens,
                  cost_usd=response.cost_usd)
        messages = state["messages"] + [response.as_message()]
        if response.tool_calls:
            return {"messages": messages, "idle_turns": 0}
        idle = state["idle_turns"] + 1
        if idle >= 2:
            return {"messages": messages, "idle_turns": idle, "stop_reason": "no_tool_call"}
        return {"messages": messages + [{"role": "user", "content": NUDGE}], "idle_turns": idle}

    def tools_node(state: AgentState) -> dict:
        messages = list(state["messages"])
        n = state["tool_calls"]
        stop = ""
        for call in messages[-1]["tool_calls"]:
            if ctx.finished or n >= max_steps:
                text, is_error, payment = json.dumps({"error": "not executed: run already ended"}), True, None
            else:
                n += 1
                if ctx.on_step:
                    ctx.on_step(n, call.name)
                text, is_error, payment = ctx.call(call.name, call.arguments)
                log.write(type="tool", step=n, tool=call.name, arguments=call.arguments, result=text,
                          is_error=is_error, payment=payment)
            messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": text,
                             "is_error": is_error})
        if ctx.finished:
            stop = "finished"
        elif n >= max_steps:
            stop = "step_limit"
        elif out_of_time():
            stop = "timeout"
        return {"messages": messages, "tool_calls": n, "stop_reason": stop}

    def after_llm(state: AgentState) -> str:
        if state["stop_reason"]:
            return END
        return "tools" if state["messages"][-1].get("tool_calls") else "llm"

    def after_tools(state: AgentState) -> str:
        return END if state["stop_reason"] else "llm"

    graph = StateGraph(AgentState)
    graph.add_node("llm", llm_node)
    graph.add_node("tools", tools_node)
    graph.set_entry_point("llm")
    graph.add_conditional_edges("llm", after_llm, {"tools": "tools", "llm": "llm", END: END})
    graph.add_conditional_edges("tools", after_tools, {"llm": "llm", END: END})
    app = graph.compile()

    user = USER_TEMPLATE.format(goal=goal, base_url=ctx.base_url)
    log.write(type="start", system_prompt=system_prompt, user=user, model=getattr(llm, "model", ""),
              max_steps=max_steps, timeout_s=timeout_s, temperature=temperature)
    final = app.invoke(
        {"messages": [{"role": "user", "content": user}], "tool_calls": 0, "idle_turns": 0, "stop_reason": ""},
        config={"recursion_limit": 4 * max_steps + 20},
    )
    result = AgentResult(
        finished=ctx.finished, summary=ctx.summary, stop_reason=final["stop_reason"] or "unknown",
        tool_calls=final["tool_calls"], llm_calls=totals["llm_calls"], usage=totals["usage"],
        cost_usd=totals["cost"], wall_s=time.time() - t_start, payments=list(ctx.payments),
    )
    log.write(type="end", finished=result.finished, summary=result.summary, stop_reason=result.stop_reason,
              tool_calls=result.tool_calls, llm_calls=result.llm_calls, cost_usd=result.cost_usd,
              wall_s=result.wall_s)
    return result
