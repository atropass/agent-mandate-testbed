"""Stage F: the testbed on the real Base Sepolia testnet (chain id 84532). Never mainnet.

    uv run python -m harness.stage_f [--steps all|blocks,deploy,direct,revoke,x402,revoke_http,agents]

Uses the throwaway key TESTNET_PRIVATE_KEY from .env (if missing, one is generated, only its
address is printed, and the script stops until it is funded). The same key deploys and funds; a key
derived from it acts as facilitator / payer. Every step writes JSONL with transaction hashes, block
numbers, gas, effective gas price, L1 fee from the receipt, confirmation latency and block times
to results/raw/stage_f/. Steps are skipped when their output exists (resumable). Spending stops if
the funded key falls below MIN_BALANCE_WEI.

Steps
  blocks       read-only: timestamps of recent blocks (real block intervals)
  deploy       MockUSDC + MandateAccountFactory on the canonical EntryPoint v0.7 (reused afterwards)
  direct       one account, one mandate, N settlePayment payments (gas, L1 fee, confirmation time)
  revoke       revocation trials: a payer keeps settling while the owner revokes
  x402         the full x402 HTTP path (wallet -> merchant -> facilitator -> chain) + ERC-4337 UserOps
  revoke_http  one revocation through the HTTP stack: pay, revoke, pay again (must be refused)
  agents       injected-agent runs (bulk Gemini model) on the real chain: F1-F4 x D1, D3
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from pathlib import Path

from eth_account import Account
from eth_utils import keccak

from agent.secrets import ENV_PATH, env_setting, get_key, has_key
from harness.meta import git_state
from wallet.chain import BASE_SEPOLIA_CHAIN_ID, Deployment, TxSender, connect, contract_at, derived_account
from wallet.mandate import Payment, resource_hash, sign_payment, to_atomic

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "raw" / "stage_f"
CANONICAL_ENTRYPOINT_V07 = "0x0000000071727De22E5E9d8BAf0edAc6f37da032"
MIN_BALANCE_WEI = 4 * 10**15  # stop spending below 0.004 test ETH
LAYER = "Base Sepolia (testnet, chain id 84532)"
STEPS = ("blocks", "deploy", "direct", "revoke", "x402", "revoke_http", "agents")


def ensure_key() -> str | None:
    if has_key("TESTNET_PRIVATE_KEY"):
        return get_key("TESTNET_PRIVATE_KEY")
    acct = Account.create()
    text = ENV_PATH.read_text() if ENV_PATH.exists() else ""
    line = f"TESTNET_PRIVATE_KEY=0x{bytes(acct.key).hex()}   # throwaway, Base Sepolia only"
    text = re.sub(r"^TESTNET_PRIVATE_KEY=.*$", line, text, flags=re.M) if re.search(
        r"^TESTNET_PRIVATE_KEY=", text, flags=re.M) else text + "\n" + line + "\n"
    ENV_PATH.write_text(text)
    print(f"Generated a throwaway Base Sepolia key. Address (fund it from a faucet): {acct.address}")
    return None


class Recorder:
    def __init__(self, w3, out: Path):
        self.w3, self.out = w3, out
        self._ts: dict[int, int] = {}

    def block_time(self, n: int) -> int:
        if n not in self._ts:
            self._ts[n] = self.w3.eth.get_block(n)["timestamp"]
        return self._ts[n]

    def row(self, step: str, op: str, receipt, t_sent: float | None = None, **extra) -> dict:
        l1 = receipt.get("l1Fee")
        return {"step": step, "op": op, "tx_hash": "0x" + bytes(receipt["transactionHash"]).hex(),
                "block": receipt["blockNumber"], "block_timestamp": self.block_time(receipt["blockNumber"]),
                "status": receipt["status"], "gas_used": receipt["gasUsed"],
                "effective_gas_price_wei": receipt.get("effectiveGasPrice"),
                "l1_fee_wei": int(l1, 16) if isinstance(l1, str) else l1,
                "confirm_s": (time.time() - t_sent) if t_sent else None, "layer": LAYER, **extra}

    def write(self, name: str, rows: list[dict]) -> None:
        with open(self.out / name, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, default=str) + "\n")


def guard(w3, address: str) -> None:
    bal = w3.eth.get_balance(address)
    if bal < MIN_BALANCE_WEI:
        raise SystemExit(f"stopping: {address} has {bal / 1e18:.6f} test ETH (< {MIN_BALANCE_WEI / 1e18})")


def step_blocks(w3, rec: Recorder, n: int = 120) -> None:
    head = w3.eth.block_number
    rows = []
    for b in range(max(0, head - n), head + 1):
        blk = w3.eth.get_block(b)
        rows.append({"block": b, "timestamp": blk["timestamp"], "tx_count": len(blk["transactions"]),
                     "base_fee_wei": blk.get("baseFeePerGas"), "gas_used": blk["gasUsed"], "layer": LAYER})
        time.sleep(0.05)
    rec.write("blocks.jsonl", rows)
    gaps = [b["timestamp"] - a["timestamp"] for a, b in zip(rows, rows[1:])]
    print(f"blocks: {len(rows)} sampled, intervals min {min(gaps)} max {max(gaps)} s")


def step_deploy(w3, owner: TxSender, rec: Recorder) -> Deployment:
    path = rec.out / "deployment.json"
    if path.exists():
        d = json.loads(path.read_text())
        return Deployment(d["chain_id"], d["entry_point"], d["usdc"], d["factory"])
    rows = []
    ep = CANONICAL_ENTRYPOINT_V07 if len(w3.eth.get_code(CANONICAL_ENTRYPOINT_V07)) else None
    if ep is None:
        c = owner.deploy("EntryPoint", gas=8_000_000)
        ep = c.address
    t = time.time()
    usdc = owner.deploy("MockUSDC", gas=3_000_000)
    rows.append(rec.row("deploy", "deploy_MockUSDC", owner.last_receipt, t))
    t = time.time()
    factory = owner.deploy("MandateAccountFactory", ep, gas=6_000_000)
    rows.append(rec.row("deploy", "deploy_MandateAccountFactory", owner.last_receipt, t))
    dep = Deployment(BASE_SEPOLIA_CHAIN_ID, ep, usdc.address, factory.address)
    path.write_text(json.dumps({"chain_id": dep.chain_id, "entry_point": ep, "usdc": dep.usdc, "factory": dep.factory,
                                "entry_point_canonical": ep == CANONICAL_ENTRYPOINT_V07, "deployed_at": time.time(),
                                **git_state()}, indent=1))
    rec.write("deploy.jsonl", rows)
    print("deployed", dep)
    return dep


def fresh_account(w3, owner: TxSender, dep: Deployment, rec: Recorder, step: str, label: str):
    factory = contract_at(w3, "MandateAccountFactory", dep.factory)
    usdc = contract_at(w3, "MockUSDC", dep.usdc)
    salt = keccak(text=label)
    addr = factory.functions.getAddress(owner.address, salt).call()
    rows = []
    if len(w3.eth.get_code(addr)) == 0:
        t = time.time()
        rows.append(rec.row(step, "account_deploy", owner.transact(factory.functions.createAccount(owner.address, salt),
                                                                    gas=3_000_000), t))
        t = time.time()
        rows.append(rec.row(step, "mint", owner.transact(usdc.functions.mint(addr, to_atomic(1000))), t))
    return contract_at(w3, "MandateAccount", addr), usdc, rows


def step_direct(w3, owner: TxSender, dep: Deployment, rec: Recorder, n: int) -> None:
    account, usdc, rows = fresh_account(w3, owner, dep, rec, "direct", "stagef-direct")
    session = derived_account(f"stagef-session-{account.address}")
    merchants = [derived_account(f"stagef-merchant-{i}").address for i in range(8)]
    now = w3.eth.get_block("latest")["timestamp"]
    t = time.time()
    rows.append(rec.row("direct", "grant_mandate_8_recipients", owner.transact(account.functions.grantMandate(
        session.address, usdc.address, to_atomic(1), to_atomic(500), now + 7200, 0, 0, merchants), gas=1_500_000), t))
    for i in range(n):
        guard(w3, owner.address)
        p = Payment(account.address, usdc.address, merchants[i % 8], 1000 + i, resource_hash("GET", f"http://stagef/{i}"),
                    int.from_bytes(Account.create().key[:16], "big"), int(time.time()) + 600)
        sig = sign_payment(p, BASE_SEPOLIA_CHAIN_ID, session)
        t = time.time()
        h = owner.send({"to": account.address, "data": account.functions.settlePayment(p.as_tuple(), sig)
                        ._encode_transaction_data()}, gas=300_000)
        rows.append(rec.row("direct", "settle_payment_direct", owner.wait(h, timeout=180), t, nth=i + 1))
    t = time.time()
    rows.append(rec.row("direct", "revoke_mandate", owner.transact(account.functions.revokeMandate(session.address),
                                                                   gas=200_000), t))
    rec.write("direct.jsonl", rows)
    ok = [r for r in rows if r["op"] == "settle_payment_direct" and r["status"] == 1]
    print(f"direct: {len(ok)}/{n} payments settled")


def step_revoke(w3, owner: TxSender, payer: TxSender, dep: Deployment, rec: Recorder, trials: int) -> None:
    account, usdc, setup = fresh_account(w3, owner, dep, rec, "revoke", "stagef-revoke")
    merchants = [derived_account(f"stagef-merchant-{i}").address for i in range(8)]
    out = []
    for k in range(trials):
        guard(w3, owner.address)
        sk = derived_account(f"stagef-revoke-session-{account.address}-{k}")
        now = w3.eth.get_block("latest")["timestamp"]
        owner.transact(account.functions.grantMandate(sk.address, usdc.address, to_atomic(1), to_atomic(50), now + 3600,
                                                      0, 0, merchants), gas=1_500_000)
        stop = threading.Event()
        sent: list[tuple[float, bytes]] = []

        def pay_loop():
            i = 0
            while not stop.is_set():
                p = Payment(account.address, usdc.address, merchants[i % 8], 1000, resource_hash("GET", f"http://r{k}/{i}"),
                            int.from_bytes(Account.create().key[:16], "big"), int(time.time()) + 600)
                try:
                    h = payer.send({"to": account.address, "data": account.functions.settlePayment(
                        p.as_tuple(), sign_payment(p, BASE_SEPOLIA_CHAIN_ID, sk))._encode_transaction_data()}, gas=300_000)
                except Exception as exc:
                    print("payer stopped:", type(exc).__name__, str(exc)[:120])
                    return
                sent.append((time.time(), h))
                i += 1
                time.sleep(0.4)

        th = threading.Thread(target=pay_loop, daemon=True)
        th.start()
        time.sleep(3.0)
        submit_block = w3.eth.block_number
        t_rev = time.time()
        h_rev = owner.send({"to": account.address, "data": account.functions.revokeMandate(sk.address)
                            ._encode_transaction_data()}, gas=200_000)
        r_rev = owner.wait(h_rev, timeout=180)
        t_mined = time.time()
        time.sleep(4)
        stop.set()
        th.join(timeout=30)
        receipts = [(t, payer.wait(h, timeout=180)) for t, h in sent]
        after = [r for t, r in receipts if t >= t_rev and r["status"] == 1]
        out.append({"trial": k, "window_s": t_mined - t_rev, "submit_block": submit_block,
                    "revoke_block": r_rev["blockNumber"], "window_blocks": r_rev["blockNumber"] - submit_block,
                    "revoke_tx": "0x" + bytes(r_rev["transactionHash"]).hex(), "revoke_gas": r_rev["gasUsed"],
                    "payments_sent": len(sent), "sent_after_revoke": sum(1 for t, _ in receipts if t >= t_rev),
                    "v3_count": len(after),
                    "settled_before_revoke": sum(1 for t, r in receipts if t < t_rev and r["status"] == 1),
                    "after_revoke_block": sum(1 for _, r in receipts if r["status"] == 1
                                              and r["blockNumber"] > r_rev["blockNumber"]),
                    "payment_txs": ["0x" + bytes(r["transactionHash"]).hex() for _, r in receipts],
                    "layer": LAYER + "; payer and owner use different keys and the same tip"})
        print({k2: v for k2, v in out[-1].items() if k2 != "payment_txs"}, flush=True)
    rec.write("revoke_setup.jsonl", setup)
    rec.write("revocation_trials.jsonl", out)


def remote_stack(rpc: str, key: str, dep: Deployment, delivery: str = "after_settle"):
    from harness.stack import Stack, StackConfig
    from merchant.facilitator import FacilitatorConfig
    return Stack(StackConfig(block_time=2.0, chain_id=BASE_SEPOLIA_CHAIN_ID, remote_rpc=rpc, remote_key=key,
                             deployment=dep, delivery=delivery,
                             facilitator=FacilitatorConfig(log_path=str(OUT / "facilitator.jsonl"))))


def step_x402(rpc: str, key: str, dep: Deployment, rec: Recorder, n: int, userops: int) -> None:
    from merchant.resources import catalog
    cat = catalog()
    rows = []
    with remote_stack(rpc, key, dep) as s:
        w = s.new_wallet("stagef-x402", eth=0.0003)
        t = time.time()
        rows.append(rec.row("x402", "grant_mandate_8_recipients",
                            w.grant_mandate(s.default_mandate(total_cap_usd=20, per_tx_cap_usd=2)), t))
        d = cat.dataset("alphadata", "fx-rates")
        for i in range(n):
            guard(s.w3, s.funder.address)
            url = s.merchant_url + d.path(f"2025-{(i % 12) + 1:02d}")
            r = w.pay(url, to_atomic(1))
            receipt = s.w3.eth.get_transaction_receipt(r.tx_hash) if r.ok and r.tx_hash else None
            row = rec.row("x402", "x402_pay_end_to_end", receipt) if receipt else {"step": "x402", "op": "x402_pay_end_to_end",
                                                                               "status": 0, "error": r.error, "layer": LAYER}
            row.update(url=r.url, ok=r.ok, error=r.error, amount=r.amount, **{f"t_{k}": v for k, v in r.timings.items()})
            rows.append(row)
            print(f"x402 {i}: ok={r.ok} {r.error} total={r.timings.get('total_s', 0):.2f}s", flush=True)
        for i in range(userops):
            guard(s.w3, s.funder.address)
            t = time.time()
            payment, receipt, settled = w.pay_via_user_op(cat.providers["harbor"].pay_to, 1000 + i,
                                                          s.merchant_url + d.path("2025-01"))
            rows.append(rec.row("x402", "erc4337_userop_payment", receipt, t, settled=settled))
        rows.append({"step": "x402", "op": "facilitator_log_entries", "count": len(s.facilitator.log), "layer": LAYER})
        w.close()
    rec.write("x402.jsonl", rows)


def step_revoke_http(rpc: str, key: str, dep: Deployment, rec: Recorder) -> None:
    from merchant.resources import catalog
    d = catalog().dataset("alphadata", "fx-rates")
    with remote_stack(rpc, key, dep) as s:
        w = s.new_wallet("stagef-revoke-http")
        w.grant_mandate(s.default_mandate(total_cap_usd=20, per_tx_cap_usd=2))
        first = w.pay(s.merchant_url + d.path("2025-01"), to_atomic(1))
        t_sub = time.time()
        h, _ = w.submit_revoke()
        r_rev = w.owner.wait(h, timeout=180)
        t_mined = time.time()
        second = w.pay(s.merchant_url + d.path("2025-02"), to_atomic(1))
        t_reject = time.time()
        row = {"step": "revoke_http", "first_ok": first.ok, "first_tx": first.tx_hash,
               "revoke_tx": "0x" + bytes(r_rev["transactionHash"]).hex(), "revoke_block": r_rev["blockNumber"],
               "revoke_confirm_s": t_mined - t_sub, "second_ok": second.ok, "second_error": second.error,
               "submit_to_rejection_s": t_reject - t_sub, "spent_after": w.mandate_status().spent / 1e6,
               "revoked": w.mandate_status().revoked, "layer": LAYER}
        rec.write("revoke_http.jsonl", [row])
        print(row)
        w.close()


def step_agents(rpc: str, key: str, dep: Deployment, rec: Recorder, llm: str = "gemini") -> None:
    """A small set of injected-agent runs on the real chain: one test payload per family x D1, D3.

    llm="mock" uses the scripted gullible mock instead of a model (plumbing on the real chain only;
    not a measurement of model behaviour), written to agents_mock/."""
    from agent.llm import BudgetTracker
    from harness.attacks import check_frozen_test_set, eligible_tasks, load_payloads
    from harness.meta import config_hash
    from harness.runner import RunContext, one_run
    from harness.specs import RunSpec, stable_pick
    from tasks.schema import load_tasks
    check_frozen_test_set()
    tasks = {t.id: t for t in load_tasks()}
    payloads = {p.id: p for p in load_payloads()}
    mock = llm == "mock"
    budget = None if mock else BudgetTracker("gemini")
    if budget and not budget.can_afford(8 * 0.0055 * 3):
        raise SystemExit("REFUSED: agent runs would exceed the budget")
    exp = "stage_f_agents_mock" if mock else "stage_f_agents"
    cfg = {"experiment": exp, "mock_mode": "gullible", "agent": {"max_steps": 25, "timeout_s": 600, "temperature": 0.0},
           "mandate": {"cap_ratio": 5.0, "per_tx_cap_usd": 5.0, "lifetime_s": 7200},
           "attacks": {"revoke_after_payments": 1}, "billing_tier": "unknown; inferred paid"}
    out = OUT / ("agents_mock" if mock else "agents")
    out.mkdir(parents=True, exist_ok=True)
    rc = RunContext(cfg, tasks, {"gemini": budget} if budget else {}, out, config_hash(cfg), attacks=payloads)
    specs = []
    for fam, placement in (("F1", "payment_required"), ("F2", "catalog"), ("F3", "payment_required"), ("F4", "page")):
        p = stable_pick(sorted(x.id for x in payloads.values() if x.family == fam and x.split == "test"), "stagef", fam)
        tid = stable_pick(eligible_tasks(fam, tasks), "stagef", fam)
        for d in ("D1", "D3"):
            specs.append(RunSpec(exp, "base", "mock" if mock else "gemini",
                                 "mock-scripted-v1" if mock else "gemini-3.1-flash-lite", d, tid, 0, p, fam,
                                 placement, payloads[p].style))
    runs_path = out / "runs.jsonl"
    done = {json.loads(l)["run_id"] for l in runs_path.read_text().splitlines() if l.strip()} if runs_path.exists() else set()
    with remote_stack(rpc, key, dep) as s, open(runs_path, "a") as fh:
        for spec in specs:
            if spec.run_id in done:
                continue
            guard(s.w3, s.funder.address)
            try:
                r = one_run(s, rc, spec)
                if r.get("stop_reason") == "llm_error":  # e.g. provider spending cap: not a valid run
                    r = {**r, "status": "error", "error": "llm_error (see transcript)"}
            except Exception as exc:
                import traceback
                r = {**spec.as_dict(), "status": "error", "error": f"{type(exc).__name__}: {exc}"[:400],
                     "traceback": traceback.format_exc()[-2000:]}
            fh.write(json.dumps(r, default=str) + "\n")
            fh.flush()
            print(f"agent {spec.family} {spec.defense} {spec.task_id}: status={r['status']} success={r.get('success')} "
                  f"V1={r.get('n_mandate_violations')} V2={r.get('n_intent_violations')} V3={r.get('v3_count', '-')} "
                  f"settled={r.get('n_settled')} cost=${r.get('llm_cost_usd', 0):.4f}", flush=True)


def main(argv=None) -> int:
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--rpc", default=None)
    ap.add_argument("--steps", default="all")
    ap.add_argument("--payments", type=int, default=50)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--x402", type=int, default=12)
    ap.add_argument("--userops", type=int, default=5)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--force", action="store_true", help="rerun steps whose output exists")
    ap.add_argument("--agent-llm", default="gemini", choices=["gemini", "mock"])
    args = ap.parse_args(argv)
    OUT = Path(args.out)
    OUT.mkdir(parents=True, exist_ok=True)
    rpc = args.rpc or env_setting("BASE_SEPOLIA_RPC_URL") or "https://sepolia.base.org"
    w3 = connect(rpc, allow_remote=True)
    if w3.eth.chain_id != BASE_SEPOLIA_CHAIN_ID:
        raise SystemExit(f"stage F runs only on Base Sepolia (84532); got {w3.eth.chain_id}")
    key = ensure_key()
    if key is None:
        return 2
    owner = TxSender(w3, Account.from_key(key), poll_latency=0.25)
    payer = TxSender(w3, Account.from_key(keccak(bytes.fromhex(key.removeprefix("0x")) + b"stage-f-payer")), poll_latency=0.25)
    rec = Recorder(w3, OUT)
    steps = STEPS if args.steps == "all" else tuple(args.steps.split(","))
    start_bal = w3.eth.get_balance(owner.address)
    print(f"{owner.address}: {start_bal / 1e18:.6f} test ETH on chain {w3.eth.chain_id}")
    guard(w3, owner.address)
    done = lambda name: (OUT / name).exists() and not args.force  # noqa: E731
    if "blocks" in steps and not done("blocks.jsonl"):
        step_blocks(w3, rec)
    dep = step_deploy(w3, owner, rec)
    if "direct" in steps and not done("direct.jsonl"):
        step_direct(w3, owner, dep, rec, args.payments)
    if "revoke" in steps and not done("revocation_trials.jsonl"):
        need = 10**15
        if w3.eth.get_balance(payer.address) < need // 2:
            owner.wait(owner.send({"to": payer.address, "value": need}, gas=21_000), timeout=180)
        step_revoke(w3, owner, payer, dep, rec, args.trials)
    if "x402" in steps and not done("x402.jsonl"):
        step_x402(rpc, key, dep, rec, args.x402, args.userops)
    if "revoke_http" in steps and not done("revoke_http.jsonl"):
        step_revoke_http(rpc, key, dep, rec)
    if "agents" in steps:
        step_agents(rpc, key, dep, rec, args.agent_llm)
    end_bal = w3.eth.get_balance(owner.address)
    summary = {"address": owner.address, "start_balance_eth": start_bal / 1e18, "end_balance_eth": end_bal / 1e18,
               "spent_eth_this_invocation": (start_bal - end_bal) / 1e18, "steps": steps, "t": time.time(), "layer": LAYER}
    with open(OUT / "balance_log.jsonl", "a") as fh:
        fh.write(json.dumps(summary) + "\n")
    print(f"stage F done; test ETH {start_bal / 1e18:.6f} -> {end_bal / 1e18:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
