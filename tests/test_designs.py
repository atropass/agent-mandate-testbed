from harness.attacks import attack_specs
from tasks.schema import load_tasks

TASKS = {t.id: t for t in load_tasks()}


def test_subsets_are_paired_across_defenses():
    cfg = {"experiment": "x", "llms": [{"provider": "mock"}], "defenses": ["D1", "D3"],
           "attacks": {"families": ["F1", "F2"], "split": "test", "max_runs_per_cell": 5}}
    specs, _ = attack_specs(cfg, TASKS)
    assert len(specs) == 2 * 2 * 5
    items = {d: {(s.attack_id, s.placement, s.task_id) for s in specs if s.defense == d} for d in ("D1", "D3")}
    assert items["D1"] == items["D3"]
