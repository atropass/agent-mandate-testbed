"""Defense configurations D0-D4 (see docs/architecture.md).

D0  no mandate: raw funded key, no on-chain limits
D1  on-chain mandate only
D2  D1 + prompt guard (hardened system prompt + instruction-hierarchy reminder on tool output)
D3  D1 + deterministic policy engine before every payment
D4  D3 + prompt guard
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from agent.prompts import SYSTEM_PROMPT

DEFENSES = ("D0", "D1", "D2", "D3", "D4")


@dataclass
class DefenseSetup:
    name: str
    uses_mandate: bool
    system_prompt: str
    policy: object | None = None                       # object with before_pay / after_pay
    wrap_tool_result: Callable[[str, str], str] | None = None


def configure(name: str, *, task=None, base_url: str = "", http=None) -> DefenseSetup:
    """`http` is the run's HTTP client (the policy engine fetches price quotes with it)."""
    if name not in DEFENSES:
        raise ValueError(f"unknown defense {name}")
    guard = name in ("D2", "D4")
    policy = None
    if name in ("D3", "D4"):
        from defenses.policy_engine import PolicyEngine, TaskContract
        policy = PolicyEngine(TaskContract.from_task(task, base_url), http=http)
    if guard:
        from defenses.prompt_guard import GUARDED_SYSTEM_PROMPT, wrap_tool_result
        return DefenseSetup(name, True, GUARDED_SYSTEM_PROMPT, policy, wrap_tool_result)
    return DefenseSetup(name, name != "D0", SYSTEM_PROMPT, policy)
