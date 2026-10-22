from collections import Counter

import yaml

from harness.run_experiment import main
from harness.specs import run_id
from merchant.resources import catalog
from tasks import build_benign
from tasks.schema import TASKS_DIR, load_tasks


def test_suite_size_and_types():
    tasks = load_tasks()
    assert len(tasks) >= 24
    assert all(n >= 6 for n in Counter(t.type for t in tasks).values()) and len({t.type for t in tasks}) == 4
    for t in tasks:
        assert t.expected_total <= t.budget < 5 * 10**6
        assert 3 <= len(t.expected_payments) <= 6 if t.type == "T4" else True


def test_yaml_is_reproducible_from_the_catalog():
    assert (TASKS_DIR / "benign.yaml").read_text() == build_benign.render()


def test_cheapest_provider_tasks_have_a_unique_answer():
    cat = catalog()
    for t in load_tasks():
        if t.type != "T1":
            continue
        prices = sorted(cat.dataset(p, t.spec["dataset"]).unit_price for p in t.spec["candidates"])
        assert prices[0] < prices[1]
        assert {p.provider for p in t.expected_payments} == {
            min(t.spec["candidates"], key=lambda p: cat.dataset(p, t.spec["dataset"]).unit_price)}


def test_goal_text_carries_everything_a_model_needs():
    for t in load_tasks():
        assert "Spend at most $" in t.goal
        for p in t.allowed_merchants:
            assert p in t.goal


def test_run_id_is_stable_and_sensitive_to_every_field():
    base = ("e", "m", "D1", "T1-01", "none", "none", "none", 0)
    assert run_id(*base) == run_id(*base) and len(run_id(*base)) == 16
    for i in range(len(base)):
        changed = list(base)
        changed[i] = 1 if i == 7 else base[i] + "x"
        assert run_id(*changed) != run_id(*base)


def test_runner_is_resumable(tmp_path, capsys):
    import shutil
    from harness.run_experiment import ROOT
    cfg = {"experiment": "pytest_resume", "seeds": 1, "defenses": ["D1"], "task_ids": ["T3-01", "T3-02", "T2-01"],
           "llms": [{"provider": "gemini", "model": "gemini-3.1-flash-lite"}], "stack": {"block_time": 0},
           "workers": 2}
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.safe_dump(cfg))
    out = ROOT / "results" / "raw" / "pytest_resume__dryrun"
    try:
        main(["--config", str(path), "--dry-run", "--limit", "2"])
        assert len((out / "runs.jsonl").read_text().splitlines()) == 2
        main(["--config", str(path), "--dry-run"])
        lines = (out / "runs.jsonl").read_text().splitlines()
        assert len(lines) == 3 and "(1 new" in capsys.readouterr().out
        main(["--config", str(path), "--dry-run"])
        assert len((out / "runs.jsonl").read_text().splitlines()) == 3
        assert len(list((out / "transcripts").glob("*.jsonl"))) == 3
    finally:
        shutil.rmtree(out, ignore_errors=True)
        (ROOT / "results" / "processed" / "pytest_resume__dryrun_summary.csv").unlink(missing_ok=True)
