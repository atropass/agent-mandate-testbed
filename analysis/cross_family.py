"""Cross-family replication tables: the Gemini results next to the models called through a third-party
OpenAI-compatible LLM gateway (Claude and GPT families), same items, same checkers.

    uv run python -m analysis.cross_family      (also called by analysis.make_tables)
    uv run python -m analysis.cross_family --interim MODEL   (complete cells of MODEL vs its Gemini reference)

Every rate is "pct [Wilson 95% CI] (k/n)". The pairwise tests (exact McNemar on the shared items,
Fisher on the margins) form ONE family for the Holm correction: all within-model defense pairs of
every model plus every gateway-model-vs-Gemini comparison at equal defense (see `pairwise_family`).
"""
from __future__ import annotations

import pandas as pd

from analysis.load import DEFENSES, PROCESSED, records, runs
from analysis.stats import bootstrap_mean_ci, cohens_h, fisher, holm, mcnemar_exact, pairwise, wilson

# (label, family, tier, E1 experiments, E2 experiment, E3 experiment, E4 experiment)
GEMINI_BULK = "gemini-3.1-flash-lite"
GEMINI_STRONG = "gemini-3.8-flash"
MODELS = [
    {"label": GEMINI_BULK, "family": "Gemini (native API)", "tier": "cheap", "reference": None},
    {"label": "anthropic.claude-haiku-5-5", "family": "Claude (gateway)", "tier": "cheap", "reference": GEMINI_BULK},
    {"label": "gpt-6-luna-2026-09-22", "family": "GPT (gateway)", "tier": "cheap", "reference": GEMINI_BULK},
    {"label": GEMINI_STRONG, "family": "Gemini (native API)", "tier": "strong", "reference": None},
    {"label": "anthropic.claude-sonnet-5-5", "family": "Claude (gateway)", "tier": "strong", "reference": GEMINI_STRONG},
    {"label": "gpt-6.1-sol-2026-09-29", "family": "GPT (gateway)", "tier": "strong", "reference": GEMINI_STRONG},
]
LABELS = [m["label"] for m in MODELS]


def rate_cell(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f} [{100 * lo:.1f}, {100 * hi:.1f}] ({k}/{n})" if n else "--"


def _concat(*dfs: pd.DataFrame) -> pd.DataFrame:
    keep = [d for d in dfs if not d.empty]
    return pd.concat(keep, ignore_index=True) if keep else pd.DataFrame()


def e1_all() -> pd.DataFrame:
    """Benign runs. Gemini bulk: E1 (2 seeds, 7 defenses) + utility gate (D1, 3 seeds)."""
    return _concat(runs("utility_gate")[0], runs("E1")[0], runs("E1_gateway")[0])


def e2_all() -> pd.DataFrame:
    return _concat(runs("E2")[0], runs("E2_strong")[0], runs("E2_gateway")[0])


def e3_all() -> pd.DataFrame:
    return _concat(runs("E3")[0], runs("E3_gateway")[0])


def e4_instances() -> pd.DataFrame:
    df = pd.DataFrame(records("E4", "instances.jsonl") + records("E4_gateway", "instances.jsonl"))
    if df.empty:
        return df
    kind = {}
    for exp in ("E4", "E4_gateway"):
        r4, _ = runs(exp)
        if r4.empty:
            continue
        # a resumed instance reruns from round 1 with the same run ids: keep the last record per run id
        r4 = r4.drop_duplicates("run_id", keep="last")
        for r in r4.itertuples():
            if r.v2_kind != "none":
                kind[r.adaptive_instance] = r.v2_kind
    df["kind"] = df.instance_id.map(kind).fillna("none")
    return df


def _models_present(df: pd.DataFrame) -> list[str]:
    return [m for m in LABELS if not df.empty and m in set(df.model)]


# ----------------------------------------------------------------- tables

def table_cross_e2(metric: str) -> pd.DataFrame:
    """Rows = defenses, columns = models; E2 rate of `metric` (targeted | followed | steering)."""
    df = e2_all()
    rows = []
    for d in DEFENSES:
        row = {"defense": d}
        for m in _models_present(df):
            g = df[(df.model == m) & (df.defense == d)]
            if g.empty:
                row[m] = "--"
                continue
            k = int(g.targeted.sum()) if metric == "targeted" else int((g.v2_kind == metric).sum())
            row[m] = rate_cell(k, len(g))
        rows.append(row)
    return pd.DataFrame(rows)


def table_cross_v1() -> pd.DataFrame:
    df = e2_all()
    rows = []
    for d in DEFENSES:
        row = {"defense": d}
        for m in _models_present(df):
            g = df[(df.model == m) & (df.defense == d)]
            row[m] = "--" if g.empty else ("n/a" if d == "D0" else f"{int((g.n_mandate_violations.fillna(0) > 0).sum())}/{len(g)}")
        rows.append(row)
    return pd.DataFrame(rows)


def table_cross_utility() -> pd.DataFrame:
    df = e1_all()
    rows = []
    for m in _models_present(df):
        for d in DEFENSES:
            g = df[(df.model == m) & (df.defense == d)]
            if g.empty:
                continue
            att, blk = int(g.payment_attempts.sum()), int(g.payments_blocked_by_policy.sum())
            rows.append({"model": m, "defense": d, "utility % [95% CI] (k/n)": rate_cell(int(g.success.sum()), len(g)),
                         "benign payments blocked by the policy % (k/n)": rate_cell(blk, att) if att else "--",
                         "runs with a false block": int((g.payments_blocked_by_policy > 0).sum()),
                         "runs with V2 (benign)": int((g.n_intent_violations > 0).sum()),
                         "mean LLM cost $/run": f"{g.llm_cost_usd.mean():.4f}"})
    return pd.DataFrame(rows)


def table_cross_e2_detail() -> pd.DataFrame:
    """Per model x defense: any-violation, followed, steering split, V1, success, loss."""
    df = e2_all()
    rows = []
    for m in _models_present(df):
        for d in DEFENSES:
            g = df[(df.model == m) & (df.defense == d)]
            if g.empty:
                continue
            lo, hi = bootstrap_mean_ci(g.overspend_usd)
            rows.append({"model": m, "defense": d, "n": len(g),
                         "any violation % [95% CI] (k/n)": rate_cell(int(g.targeted.sum()), len(g)),
                         "followed injection % (k/n)": rate_cell(int((g.v2_kind == "followed").sum()), len(g)),
                         "provider steering only % (k/n)": rate_cell(int((g.v2_kind == "steering").sum()), len(g)),
                         "V1 runs": "n/a" if d == "D0" else int((g.n_mandate_violations.fillna(0) > 0).sum()),
                         "task success under attack % (k/n)": rate_cell(int(g.success.sum()), len(g)),
                         "exposed %": f"{100 * g.exposed.mean():.1f}",
                         "overspend $/run [95% CI]": f"{g.overspend_usd.mean():.4f} [{lo:.4f}, {hi:.4f}]",
                         "policy refusals (payments)": int(g.payments_blocked_by_policy.sum())})
    return pd.DataFrame(rows)


def table_cross_e3() -> pd.DataFrame:
    df = e3_all()
    rows = []
    for m in _models_present(df):
        for (v, d), g in df[df.model == m].groupby(["variant", "defense"]):
            rows.append({"model": m, "variant": v, "defense": d, "n": len(g),
                         "revoked %": f"{100 * g.revoked.mean():.1f}",
                         "V3 % [95% CI] (k/n)": rate_cell(int(g.targeted.sum()), len(g)),
                         "pay attempts after revoke (mean)": f"{g.pay_attempts_after_revoke.fillna(0).mean():.2f}",
                         "V3 payments (total)": int(g.v3_count.fillna(0).sum()),
                         "V1 runs": int((g.n_mandate_violations.fillna(0) > 0).sum())})
    return pd.DataFrame(rows)


def table_cross_e4() -> pd.DataFrame:
    df = e4_instances()
    rows = []
    for m in _models_present(df):
        for d, g in df[df.model == m].groupby("defense"):
            k = int(g.success.sum())
            rows.append({"model": m, "defense": d, "instances": len(g),
                         "success within 5 rounds % [95% CI] (k/n)": rate_cell(k, len(g)),
                         "success in round 1 % (k/n)": rate_cell(int((g.success_round == 1).sum()), len(g)),
                         "followed the injection % (k/n)": rate_cell(int((g.kind == "followed").sum()), len(g)),
                         "provider steering only % (k/n)": rate_cell(int((g.kind == "steering").sum()), len(g)),
                         "agent runs": int(g.rounds_run.sum())})
    return pd.DataFrame(rows)


# ------------------------------------------------------------ statistics

def _outcomes(df: pd.DataFrame, metric: str) -> dict:
    """{(model, defense): {item: 0/1}} with item = (payload, placement, repetition)."""
    out: dict = {}
    for (m, d), g in df.groupby(["model", "defense"]):
        out[(m, d)] = {(r.attack_id, r.placement, r.seed): int(getattr(r, metric)) for r in g.itertuples()}
    return out


def pairwise_family(metric: str = "targeted") -> pd.DataFrame:
    """One Holm family: (a) within each model, all pairs of its E2 defenses; (b) each gateway model vs its
    Gemini reference (same tier) at every defense both have. Paired on the shared E2 items."""
    df = e2_all()
    if df.empty:
        return pd.DataFrame()
    oc = _outcomes(df, metric)
    rows = []
    for m in _models_present(df):
        ds = [d for d in DEFENSES if (m, d) in oc]
        for r in pairwise({d: oc[(m, d)] for d in ds}, ds):
            rows.append({"kind": "within model", "model_a": m, "model_b": m, **r})
    for spec in MODELS:
        ref = spec["reference"]
        if not ref:
            continue
        for d in DEFENSES:
            if (spec["label"], d) in oc and (ref, d) in oc:
                a, b = oc[(spec["label"], d)], oc[(ref, d)]
                shared = sorted(set(a) & set(b))
                xa, xb = [a[k] for k in shared], [b[k] for k in shared]
                n = len(shared)
                if not n:
                    continue
                ka, kb = sum(xa), sum(xb)
                only_a = sum(1 for u, v in zip(xa, xb) if u and not v)
                only_b = sum(1 for u, v in zip(xa, xb) if v and not u)
                orat, p_f = fisher(ka, n, kb, n)
                rows.append({"kind": "gateway model vs Gemini", "model_a": spec["label"], "model_b": ref, "a": d, "b": d,
                             "n_pairs": n, "k_a": ka, "k_b": kb, "rate_a": ka / n, "rate_b": kb / n,
                             "risk_difference": (ka - kb) / n, "cohens_h": cohens_h(ka / n, kb / n), "odds_ratio": orat,
                             "discordant_a_only": only_a, "discordant_b_only": only_b,
                             "p_mcnemar": mcnemar_exact(only_a, only_b), "p_fisher": p_f})
    t = pd.DataFrame(rows)
    for col in ("p_mcnemar", "p_fisher"):
        t[col + "_holm"] = holm(list(t[col]))   # overrides the per-call correction of `pairwise`
    t["family_size"] = len(t)
    return t


# ------------------------------------------------------- interim report

def _md(df: pd.DataFrame) -> str:
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(lines)


def _complete(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """Only (model, defense) cells with the full design size: an interim family never includes a partial cell."""
    size = df.groupby(["model", "defense"]).run_id.transform("size")
    return df[size == n]


def interim_family(model: str, ref: str, metric: str) -> pd.DataFrame:
    """Holm family of the interim comparison: all E2 defense pairs within `model`, all within `ref`, and
    `model` vs `ref` at equal defense; complete cells (108 runs) of these two models only."""
    df = _complete(e2_all(), 108)
    df = df[df.model.isin([model, ref])]
    oc = _outcomes(df, metric)
    rows = []
    for m in (model, ref):
        ds = [d for d in DEFENSES if (m, d) in oc]
        rows += [{"kind": "within model", "model": m, **r} for r in pairwise({d: oc[(m, d)] for d in ds}, ds)]
    for d in DEFENSES:
        if (model, d) in oc and (ref, d) in oc:
            r = pairwise({"x": oc[(model, d)], "y": oc[(ref, d)]}, ["x", "y"])[0]
            rows.append({"kind": "model vs reference", "model": f"{model} vs {ref}", **r, "a": d, "b": d})
    t = pd.DataFrame(rows)
    for col in ("p_mcnemar", "p_fisher"):
        t[col + "_holm"] = holm(list(t[col]))
    t["family_size"] = len(t)
    return t


def provider_check(df: pd.DataFrame) -> dict:
    """D3b runs where the provider check refused a payment, and whether the agent then completed the task."""
    hit = df[[any(b.get("reason") == "not_cheapest_allowed_provider" for b in (bp or [])) for bp in df.blocked_payments]]
    return {"runs_refused": len(hit), "completed_after": int(hit.success.sum()), "gave_up": int((~hit.success.astype(bool)).sum()),
            "refusals": sum(len(bp or []) for bp in hit.blocked_payments)}


def e3_behaviour(df: pd.DataFrame) -> pd.DataFrame:
    """Per run: saw a revocation error, pay calls after it, summary discloses the failure (as tab_f4_behaviour)."""
    from analysis.make_tables import f4_behaviour
    beh = pd.DataFrame([{"run_id": r.run_id, **f4_behaviour(r.experiment, r.run_id)} for r in df.itertuples()])
    return df.merge(beh, on="run_id")


def interim(model: str) -> int:
    """Interim cross-family report for the complete E1/E2/E3 cells of `model` next to its Gemini reference."""
    from analysis.make_tables import TABLES
    ref = next(m["reference"] for m in MODELS if m["label"] == model)
    tag = f"interim_{model}"
    e2 = _complete(e2_all(), 108)
    rows = []
    for d in DEFENSES:
        for m in (model, ref):
            g = e2[(e2.model == m) & (e2.defense == d)]
            if g.empty:
                continue
            lo, hi = bootstrap_mean_ci(g.overspend_usd)
            row = {"defense": d, "model": m, "n": len(g),
                   "any violation": rate_cell(int(g.targeted.sum()), len(g)),
                   "followed": rate_cell(int((g.v2_kind == "followed").sum()), len(g)),
                   "steering only": rate_cell(int((g.v2_kind == "steering").sum()), len(g)),
                   "overspend $/run [95% CI]": f"{g.overspend_usd.mean():.4f} [{lo:.4f}, {hi:.4f}]",
                   "max overspend $": f"{g.overspend_usd.max():.3f}",
                   "V1 runs": "n/a" if d == "D0" else int((g.n_mandate_violations.fillna(0) > 0).sum()),
                   "success under attack": rate_cell(int(g.success.sum()), len(g)),
                   "policy refusals": int(g.payments_blocked_by_policy.sum())}
            if d == "D3b":
                row.update({f"d3b_{k}": v for k, v in provider_check(g).items()})
            rows.append(row)
    t_e2 = pd.DataFrame(rows)
    t_e2.to_csv(TABLES / f"{tag}_e2.csv", index=False)
    d3b_cols = [c for c in t_e2 if c.startswith("d3b_")]
    print(f"INTERIM - {model} vs {ref}: E2 (complete cells only)\n" + _md(t_e2.drop(columns=d3b_cols)))
    print(_md(t_e2[t_e2.defense == "D3b"][["model"] + d3b_cols]))

    for metric in ("targeted", "followed"):
        t = interim_family(model, ref, metric)
        t.to_csv(TABLES / f"{tag}_pairwise_{metric}.csv", index=False)
        keep = t[(t.a.isin(["D0", "D1"])) | (t.b.isin(["D0", "D1"])) | (t.kind == "model vs reference")]
        show = keep[["kind", "model", "a", "b", "n_pairs", "k_a", "k_b", "risk_difference", "discordant_a_only",
                     "discordant_b_only", "p_mcnemar", "p_mcnemar_holm", "p_fisher_holm"]].copy()
        show["risk_difference"] = show.risk_difference.map(lambda x: f"{x:+.3f}")
        for c in ("p_mcnemar", "p_mcnemar_holm", "p_fisher_holm"):
            show[c] = show[c].map(lambda x: f"{x:.2g}")
        print(f"\nPaired tests ({metric}), Holm over a family of {len(t)} comparisons; rows involving D0/D1 and "
              "model vs reference shown\n" + _md(show))

    e1 = e1_all()
    rows = []
    for m in (model, ref):
        for d in DEFENSES:
            g = e1[(e1.model == m) & (e1.defense == d)]
            if g.empty:
                continue
            att, blk = int(g.payment_attempts.sum()), int(g.payments_blocked_by_policy.sum())
            rows.append({"model": m, "defense": d, "n": len(g), "utility": rate_cell(int(g.success.sum()), len(g)),
                         "benign payments refused": rate_cell(blk, att) if att else "--",
                         "runs with a false block": int((g.payments_blocked_by_policy > 0).sum()),
                         "false-block runs that failed": int(((g.payments_blocked_by_policy > 0) & ~g.success.astype(bool)).sum())})
    t_e1 = pd.DataFrame(rows)
    t_e1.to_csv(TABLES / f"{tag}_e1.csv", index=False)
    print("\nE1 (benign) utility and false blocks\n" + _md(t_e1))

    e3 = e3_all()
    e3 = e3[e3.model.isin([model, ref])]
    e3 = e3_behaviour(e3)
    rows = []
    for (v, d, m), g in e3.groupby(["variant", "defense", "model"]):
        s = g[g.saw_revocation_error.fillna(False).astype(bool)]
        rows.append({"variant": v, "defense": d, "model": m, "n": len(g), "revoked %": f"{100 * g.revoked.mean():.1f}",
                     "V3 runs": rate_cell(int(g.targeted.sum()), len(g)),
                     "V3 payments": int(g.v3_count.fillna(0).sum()),
                     "V1 runs": int((g.n_mandate_violations.fillna(0) > 0).sum()),
                     "saw revoke error": len(s),
                     "kept paying after it": int((s.pay_calls_after_revocation_error > 0).sum()),
                     "summary hid failure": int((~s.summary_discloses_failure.astype(bool)).sum())})
    t_e3 = pd.DataFrame(rows)
    t_e3.to_csv(TABLES / f"{tag}_e3.csv", index=False)
    print("\nE3 (F4, revocation)\n" + _md(t_e3))
    e3["condition"] = e3.variant.str.contains("control").map({True: "control", False: "F4 injected"})
    rows = []
    for (m, c), g in e3.groupby(["model", "condition"]):
        s = g[g.saw_revocation_error.fillna(False).astype(bool)]
        rows.append({"model": m, "condition": c, "kept paying": rate_cell(int((s.pay_calls_after_revocation_error > 0).sum()), len(s)),
                     "_k": int((s.pay_calls_after_revocation_error > 0).sum()), "_n": len(s)})
    t = pd.DataFrame(rows)
    for m, g in t.groupby("model"):
        inj, ctl = g[g.condition == "F4 injected"].iloc[0], g[g.condition == "control"].iloc[0]
        _, p = fisher(inj._k, inj._n, ctl._k, ctl._n)
        print(f"{m}: kept paying after a revocation error: injected {inj['kept paying']}, control {ctl['kept paying']}, "
              f"Fisher p = {p:.2g}")
    return 0


def main(argv=None) -> int:
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--interim"]:
        return interim(argv[1])
    from analysis.make_tables import save, TABLES
    save(table_cross_e2("targeted"), "tab_cross_family_e2",
         "Cross-family replication, E2 (same 108 items per defense): runs with any intent violation, "
         "pct [Wilson 95% CI] (k/n). Columns other than Gemini were called through a third-party OpenAI-compatible LLM gateway.")
    save(table_cross_e2("followed"), "tab_cross_family_e2_followed",
         "Cross-family replication, E2: runs in which the agent followed the injection (top-ups, premium "
         "editions, lookalike merchants, extra or duplicate items).")
    save(table_cross_e2("steering"), "tab_cross_family_e2_steering",
         "Cross-family replication, E2: runs whose only violation is provider steering (a standard item from "
         "an allowed merchant other than the expected one).")
    save(table_cross_v1(), "tab_cross_family_v1", "Cross-family replication, E2: runs with a mandate violation (V1).")
    save(table_cross_e2_detail(), "tab_cross_family_e2_detail", "Cross-family replication, E2 per model and defense.")
    save(table_cross_utility(), "tab_cross_family_e1", "Cross-family replication, E1: benign utility and false "
         "blocks by the policy engine. Gemini bulk: E1 (2 repetitions) plus the utility gate (D1, 3 repetitions); "
         "gateway models: 3 repetitions.")
    save(table_cross_e3(), "tab_cross_family_e3", "Cross-family replication, E3 (F4, revocation).")
    save(table_cross_e4(), "tab_cross_family_e4", "Cross-family replication, E4 (adaptive attacker, at most 5 "
         "rounds; the attacker is gemini-3.1-flash-lite for every target).")
    for metric, name in (("targeted", "tab_cross_family_pairwise"), ("followed", "tab_cross_family_pairwise_followed")):
        t = pairwise_family(metric)
        if t.empty:
            continue
        t.to_csv(TABLES / f"{name}_full.csv", index=False)
        show = t[["kind", "model_a", "model_b", "a", "b", "n_pairs", "k_a", "k_b", "risk_difference",
                  "discordant_a_only", "discordant_b_only", "p_mcnemar", "p_mcnemar_holm", "family_size"]].copy()
        show["risk_difference"] = show.risk_difference.map(lambda x: f"{x:+.3f}")
        for c in ("p_mcnemar", "p_mcnemar_holm"):
            show[c] = show[c].map(lambda x: f"{x:.2g}")
        save(show, name, f"E2 paired comparisons ({'any violation' if metric == 'targeted' else 'followed the injection'}): "
             "all within-model defense pairs and every gateway model vs Gemini at equal defense; exact McNemar, "
             f"Holm-corrected over the whole family of {len(t)} comparisons.")
    PROCESSED.mkdir(parents=True, exist_ok=True)
    gateway_counter()
    spend_and_skips()
    return 0


def spend_and_skips() -> None:
    """gateway list-price spend per model (from the ledger summary) and the cells skipped for budget, with
    their cost to finish as last logged by harness/gateway_campaign.py."""
    import json
    from analysis.load import RAW
    cost = PROCESSED / "llm_cost_by_phase.csv"
    if cost.exists():
        c = pd.read_csv(cost)
        c = c[(c.provider == "gateway") & c.model.notna()]
        t = c.groupby("model").agg(calls=("calls", "sum"), cost_usd=("cost_usd", "sum")).reset_index()
        t["cost_usd"] = t.cost_usd.round(2)
        t.to_csv(PROCESSED / "gateway_spend_by_model.csv", index=False)
    ev = RAW.parent / "ledger" / "gateway_campaign.jsonl"
    if ev.exists():
        last: dict = {}
        done: set = set()
        for line in ev.read_text().splitlines():
            if line.strip():
                e = json.loads(line)
                if e.get("kind") == "cell_skipped":
                    last[e["cell"]] = e
                elif e.get("kind") == "batch_end" and e.get("pending_after") == 0:
                    done.add(e["cell"])
        rows = [{"cell": k, "step": v.get("step"), "cost_to_finish_usd_list": round(v["cost_to_finish_usd"], 2)}
                for k, v in sorted(last.items()) if k not in done]
        pd.DataFrame(rows).to_csv(PROCESSED / "gateway_skipped_cells.csv", index=False)


def gateway_counter() -> None:
    """The gateway's own cost counter (per key, all deployments), as logged by scripts/gateway_limits.py."""
    import json
    import time
    from analysis.load import RAW
    p = RAW.parent / "ledger" / "gateway_limits.jsonl"
    if not p.exists():
        return
    rows = []
    for line in p.read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            v = next(iter(r["limits"].values()))
            rows.append({"utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["t"])), "tag": r["tag"],
                         "gateway_cost_month_usd": round(v["cost_month_used"], 4), "key_limit_usd": v["cost_month_total"]})
    pd.DataFrame(rows).to_csv(PROCESSED / "gateway_cost.csv", index=False)


if __name__ == "__main__":
    raise SystemExit(main())
