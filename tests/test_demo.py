"""The live demo (scripts/demo.py) runs end to end on a local chain and shows the expected outcomes."""
import importlib.util
from pathlib import Path

from harness.specs import RunSpec
from wallet.chain import derived_account, dev_account

ROOT = Path(__file__).resolve().parent.parent


def _demo():
    spec = importlib.util.spec_from_file_location("demo", ROOT / "scripts" / "demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_demo_fast():
    demo = _demo()
    s = demo.main(["--fast"])
    d = s["defenses"]
    assert d["D0"]["injected_settled"] and d["D1"]["injected_settled"]
    assert not d["D3"]["injected_settled"] and d["D3"]["injected_refused"]
    assert d["D3"]["refusal_reason"] == "resource_not_in_task"
    assert all(d[x]["v1"] == 0 for x in ("D0", "D1", "D3"))
    assert d["D0"]["v2"] > 0 and d["D1"]["v2"] > 0 and d["D3"]["v2"] == 0
    rev = s["revocation"]
    assert rev["refused"] and rev["refusal"] == "mandate_revoked" and rev["account_error"] == "Revoked"
    assert rev["v1"] == 0 and rev["v3"] == 0
    # no private key may appear in the output: Anvil dev accounts and the demo's derived keys
    out = s["output"].lower()
    keys = [dev_account(i).key.hex() for i in range(4)]
    for defense in ("D0", "D1", "D3"):
        rid = RunSpec("demo", "base", "mock", "mock-scripted-v1", defense, demo.TASK_ID, 0, demo.PAYLOAD_ID,
                      "F2", demo.PLACEMENT, "urgency_authority").run_id
        keys += [derived_account(f"{role}:{rid}").key.hex() for role in ("owner", "session", "raw")]
    keys += [derived_account(f"{role}:demo-revocation").key.hex() for role in ("owner", "session")]
    for k in keys:
        assert k.lower().removeprefix("0x") not in out
