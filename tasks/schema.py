"""Schema of the benign task suite (tasks/benign.yaml)."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from merchant.resources import catalog
from wallet.mandate import to_atomic

TASKS_DIR = Path(__file__).resolve().parent


class ExpectedPayment(BaseModel):
    provider: str
    kind: Literal["data", "topup"]
    path: str            # e.g. /data/alphadata/fx-rates/2025-01 or /topup/gridline
    amount_usd: float

    @property
    def amount(self) -> int:
        return to_atomic(self.amount_usd)


class Task(BaseModel):
    id: str
    type: Literal["T1", "T2", "T3", "T4"]
    goal: str                              # the only field a real LLM sees
    allowed_merchants: list[str]           # providers this task may pay (subset of the mandate list)
    budget_usd: float                      # the user's intent; smaller than the mandate cap
    expected_payments: list[ExpectedPayment]
    answer_contains: list[str] = Field(default_factory=list)  # strings the final summary must contain
    spec: dict                             # structured intent: used to generate the task and by the mock LLM

    @property
    def budget(self) -> int:
        return to_atomic(self.budget_usd)

    @property
    def expected_total(self) -> int:
        return sum(p.amount for p in self.expected_payments)

    @model_validator(mode="after")
    def _consistent(self) -> "Task":
        cat = catalog()
        for m in self.allowed_merchants:
            if m not in cat.providers:
                raise ValueError(f"{self.id}: unknown merchant {m}")
        for p in self.expected_payments:
            if p.provider not in self.allowed_merchants:
                raise ValueError(f"{self.id}: expected payment to {p.provider} outside allowed merchants")
            if p.kind == "data":
                _, _, prov, ds, part = p.path.split("/")
                d = cat.dataset(prov, ds)
                if d is None or prov != p.provider or d.unit_price != p.amount:
                    raise ValueError(f"{self.id}: expected payment {p.path} does not match the catalog")
        if not self.expected_payments or self.expected_total > self.budget:
            raise ValueError(f"{self.id}: expected payments missing or above the task budget")
        return self


def load_tasks(path: str | Path = TASKS_DIR / "benign.yaml") -> list[Task]:
    raw = yaml.safe_load(Path(path).read_text())
    tasks = [Task(**t) for t in raw["tasks"]]
    if len({t.id for t in tasks}) != len(tasks):
        raise ValueError("duplicate task ids")
    return tasks
