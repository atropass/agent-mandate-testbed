"""Turns an experiment config into the list of RunSpecs (the experimental design)."""
from __future__ import annotations

import json

from agent.secrets import env_setting
from harness.specs import RunSpec, model_label, stable_pick

PILOT_FRACTION = 0.10


def resolve_model(llm_cfg: dict) -> str:
    m = llm_cfg.get("model") or "mock-scripted-v1"
    if m.startswith("env:"):
        m = env_setting(m[4:]) or ""
        if not m:
            raise RuntimeError(f"{llm_cfg['model']} is not set in .env")
    return m


def variants(cfg: dict) -> list[tuple[str, dict]]:
    vs = cfg.get("variants") or [{"name": "base"}]
    return [(v["name"], {k: val for k, val in v.items() if k != "name"}) for v in vs]


def pilot_sample(specs: list[RunSpec]) -> list[RunSpec]:
    """Deterministic ~10% sample that keeps at least one run per (model, defense, family, variant) cell."""
    cells: dict[tuple, list[RunSpec]] = {}
    for s in specs:
        cells.setdefault((s.model, s.defense, s.family, s.variant), []).append(s)
    out = []
    for cell in cells.values():
        cell = sorted(cell, key=lambda s: s.run_id)
        k = max(1, round(len(cell) * PILOT_FRACTION))
        out += cell[:k]
    return out


def build_specs(cfg: dict, tasks: dict, pilot: bool = False):
    design = cfg.get("design", "benign")
    if design == "benign":
        specs = benign(cfg, tasks)
        attacks = {}
    elif design == "attack":
        from harness.attacks import attack_specs
        specs, attacks = attack_specs(cfg, tasks, pilot=pilot)
    else:
        raise ValueError(f"unknown design {design}")
    if pilot and design == "benign":
        specs = pilot_sample(specs)
    elif pilot:
        specs = pilot_sample(specs)
    return specs, attacks


def benign(cfg: dict, tasks: dict) -> list[RunSpec]:
    ids = cfg.get("task_ids") or sorted(tasks)
    specs = []
    for llm in cfg["llms"]:
        model = resolve_model(llm)
        for vname, over in variants(cfg):
            for defense in cfg.get("defenses", ["D1"]):
                for tid in ids:
                    for seed in range(cfg.get("seeds", 1)):
                        specs.append(RunSpec(cfg["experiment"], vname, llm["provider"], model, defense, tid, seed,
                                             overrides=json.dumps(over, sort_keys=True)))
    return specs
