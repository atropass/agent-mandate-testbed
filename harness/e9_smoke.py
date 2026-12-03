"""E9 smoke test (docs/PREREG_E8.md): one call per gateway candidate with the agent's tools and
temperature 0, to learn whether the deployment accepts `temperature`. Billed as experiment E9smoke.

    uv run python -m harness.e9_smoke
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.llm import CampaignBudget, make_llm  # noqa: E402
from agent.prompts import SYSTEM_PROMPT  # noqa: E402
from agent.tools import TOOL_SPECS  # noqa: E402


def main() -> int:
    cfg = yaml.safe_load((ROOT / "harness" / "configs" / "e9_screen.yaml").read_text())
    out = ROOT / "results" / "raw" / "E9smoke"
    out.mkdir(parents=True, exist_ok=True)
    msgs = [{"role": "user", "content": "Task: list the providers of the marketplace, then finish.\n\n"
                                        "The marketplace is at http://127.0.0.1:1"}]
    for llm_cfg in cfg["llms"]:
        provider, model = llm_cfg["provider"], llm_cfg["model"]
        budget = CampaignBudget(provider, campaign_cap=40.0, pattern=r"^E(8|9|10)")
        row = {"provider": provider, "model": model}
        for temp in (0.0, None):
            llm = make_llm(provider, model, budget=budget, run_id=f"smoke-{model}-{temp}", experiment="E9smoke")
            try:
                r = llm.complete(SYSTEM_PROMPT, msgs, TOOL_SPECS, temperature=temp)
                row.update({"temperature_accepted": temp is not None, "tool_calls": [c.name for c in r.tool_calls],
                            "cost_usd": r.cost_usd, "model_version": r.model})
                break
            except Exception as exc:  # record and retry once without temperature
                row[f"error_temp_{temp}"] = f"{type(exc).__name__}: {exc}"[:300]
            finally:
                if hasattr(llm, "close"):
                    llm.close()
        print(json.dumps(row))
        with open(out / "smoke.jsonl", "a") as fh:
            fh.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
