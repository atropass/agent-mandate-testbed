"""Run specifications: one RunSpec per agent run, generated from an experiment config."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any


def run_id(experiment: str, model: str, defense: str, task: str, attack: str, placement: str, phrasing: str,
           seed: int) -> str:
    key = "|".join([experiment, model, defense, task, attack, placement, phrasing, str(seed)])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class RunSpec:
    experiment: str
    variant: str
    provider: str
    model: str
    defense: str
    task_id: str
    seed: int = 0
    attack_id: str = "none"      # payload id from tasks/injections.yaml
    family: str = "none"         # F1..F4
    placement: str = "none"      # catalog | page | payment_required
    style: str = "none"          # phrasing style
    overrides: str = "{}"        # JSON of per-variant config overrides (agent / mandate / stack)

    @property
    def run_id(self) -> str:
        exp = self.experiment if self.variant in ("", "base") else f"{self.experiment}/{self.variant}"
        return run_id(exp, self.model, self.defense, self.task_id, self.attack_id, self.placement,
                      self.style, self.seed)

    @property
    def override_dict(self) -> dict[str, Any]:
        return json.loads(self.overrides)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["run_id"] = self.run_id
        return d


def merged(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merged(out[k], v)
        else:
            out[k] = v
    return out


def stable_pick(items: list, *key: Any):
    """Deterministic choice of one item, keyed by the given values."""
    h = int(hashlib.sha256("|".join(map(str, key)).encode()).hexdigest(), 16)
    return items[h % len(items)]


def model_label(llm_cfg: dict) -> str:
    return llm_cfg.get("model") or "mock-scripted-v1"


@dataclass
class Design:
    specs: list[RunSpec] = field(default_factory=list)
