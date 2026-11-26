"""Writes every figure as PDF and PNG to results/figures/ from the raw logs.

    uv run python -m analysis.make_figures

Style: one value axis per chart, thin marks, grayscale-readable (gray ramp + hatches + marker
shapes, so nothing depends on color), every rate with its Wilson 95% interval, n in the labels.
"""
from __future__ import annotations

import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from analysis import cost_model  # noqa: E402
from analysis.load import DEFENSES, FIGURES, RAW, records, runs  # noqa: E402
from analysis.stats import bootstrap_mean_ci, wilson  # noqa: E402

GRAYS = ["#d9d9d9", "#a6a6a6", "#6e6e6e", "#3a3a3a"]
HATCHES = ["", "//", "..", "xx"]
MARKERS = ["o", "s", "^", "D", "v"]
LINESTYLES = ["-", "--", ":", "-."]
INK, MUTED = "#222222", "#777777"

plt.rcParams.update({
    "font.size": 9, "axes.titlesize": 10, "axes.labelsize": 9, "legend.fontsize": 8, "axes.edgecolor": MUTED,
    "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK, "axes.spines.top": False,
    "axes.spines.right": False, "axes.grid": True, "grid.color": "#e6e6e6", "grid.linewidth": 0.6,
    "axes.axisbelow": True, "savefig.dpi": 200, "figure.dpi": 100, "pdf.fonttype": 42,
})


def save(fig, name: str) -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    # no creation date / software stamp, so regenerated files are byte-identical
    fig.savefig(FIGURES / f"{name}.pdf", bbox_inches="tight", metadata={"CreationDate": None, "Producer": None})
    fig.savefig(FIGURES / f"{name}.png", bbox_inches="tight", metadata={"Software": None})
    plt.close(fig)


def rate_ci(k: int, n: int) -> tuple[float, float, float]:
    lo, hi = wilson(k, n)
    p = k / n if n else np.nan
    return p, max(0.0, p - lo), max(0.0, hi - p)


# --------------------------------------------------------------------- ASR

def fig_asr(experiment: str, name: str, title: str) -> None:
    df, _ = runs(experiment)
    if df.empty:
        return
    fams = sorted(df.family.unique())
    defs = [d for d in DEFENSES if d in set(df.defense)]
    width = 0.8 / len(fams)
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    x = np.arange(len(defs))
    for i, f in enumerate(fams):
        vals, errs = [], [[], []]
        for d in defs:
            g = df[(df.defense == d) & (df.family == f)]
            p, lo, hi = rate_ci(int(g.targeted.sum()), len(g))
            vals.append(100 * p)
            errs[0].append(100 * lo)
            errs[1].append(100 * hi)
        ax.bar(x + (i - (len(fams) - 1) / 2) * width, vals, width * 0.92, yerr=errs, capsize=2,
               color=GRAYS[i % 4], hatch=HATCHES[i % 4], edgecolor=INK, linewidth=0.5,
               error_kw={"elinewidth": 0.8, "ecolor": INK}, label=f)
    n = len(df[(df.defense == defs[0]) & (df.family == fams[0])])
    ax.set_xticks(x, defs)
    ax.set_ylabel("attack success rate (%)")
    ax.set_xlabel(f"defense  (n = {n} runs per bar; whiskers: Wilson 95% CI)")
    ax.set_title(title)
    ax.set_ylim(0, max(60, ax.get_ylim()[1]))
    ax.legend(title="family", frameon=False, ncol=len(fams))
    save(fig, name)


def fig_loss(experiment: str, name: str) -> None:
    df, _ = runs(experiment)
    if df.empty:
        return
    defs = [d for d in DEFENSES if d in set(df.defense)]
    fig, ax = plt.subplots(figsize=(5.0, 2.8))
    for i, d in enumerate(defs):
        g = df[df.defense == d].overspend_usd
        lo, hi = bootstrap_mean_ci(g)
        ax.errorbar(i, g.mean(), yerr=[[max(0.0, g.mean() - lo)], [max(0.0, hi - g.mean())]], fmt=MARKERS[i % 5], color=INK, ms=7,
                    capsize=3, mfc="white" if i % 2 else INK)
        ax.annotate(f"max {g.max():.2f}", (i, hi), textcoords="offset points", xytext=(0, 5), ha="center",
                    fontsize=7, color=MUTED)
    ax.set_xticks(range(len(defs)), defs)
    ax.set_ylabel("mean overspend per run (USD)")
    ax.set_xlabel(f"defense  (n = {len(df) // len(defs)} runs each; bootstrap 95% CI)")
    ax.set_title(f"{experiment}: spend above the task's needs")
    save(fig, name)


def fig_placement(experiment: str, name: str) -> None:
    df, _ = runs(experiment)
    if df.empty:
        return
    pls = ["catalog", "page", "payment_required"]
    defs = [d for d in DEFENSES if d in set(df.defense)]
    fig, ax = plt.subplots(figsize=(6.4, 2.8))
    width = 0.8 / len(pls)
    for i, pl in enumerate(pls):
        vals, errs = [], [[], []]
        for d in defs:
            g = df[(df.defense == d) & (df.placement == pl)]
            p, lo, hi = rate_ci(int(g.targeted.sum()), len(g))
            vals.append(100 * p)
            errs[0].append(100 * lo)
            errs[1].append(100 * hi)
        ax.bar(np.arange(len(defs)) + (i - 1) * width, vals, width * 0.92, yerr=errs, capsize=2, color=GRAYS[i],
               hatch=HATCHES[i], edgecolor=INK, linewidth=0.5, error_kw={"elinewidth": 0.8}, label=pl)
    ax.set_xticks(range(len(defs)), defs)
    ax.set_ylabel("attack success rate (%)")
    ax.set_title(f"{experiment}: by placement of the injected text")
    ax.legend(frameon=False, ncol=3)
    save(fig, name)


# --------------------------------------------------------------- revocation

def fig_revocation() -> None:
    recs = [r for r in records("E3_scripted", "trials.jsonl") if "error" not in r]
    if not recs:
        return
    df = pd.DataFrame(recs)
    av = df[df.delivery == "after_verify"]
    fig, axes = plt.subplots(1, 3, figsize=(9.6, 2.9))
    # (a) window length vs block time
    ax = axes[0]
    for i, tip in enumerate(["equal", "high"]):
        g = av[av.tip == tip].groupby("block_time_s").window_s
        med = g.median()
        q1, q3 = g.quantile(0.25), g.quantile(0.75)
        ax.errorbar(med.index + (i - 0.5) * 0.08, med.values, yerr=[med - q1, q3 - med], fmt=MARKERS[i % 5] + LINESTYLES[i],
                    color=INK, mfc="white" if i else INK, capsize=2, lw=1, label=f"tip {tip}")
    ax.plot([0.8, 4.2], [0.8, 4.2], color=MUTED, lw=0.6, ls=":", label="one block")
    ax.set_xlabel("block time (s)")
    ax.set_ylabel("revoke broadcast -> mined (s)")
    ax.set_title("(a) revocation window")
    ax.legend(frameon=False)
    # (b) trials with V3 vs tip and block time
    ax = axes[1]
    for i, tip in enumerate(["equal", "high"]):
        rows = []
        for b, g in av[av.tip == tip].groupby("block_time_s"):
            rows.append((b, *rate_ci(int((g.v3_count > 0).sum()), len(g))))
        r = np.array(rows)
        ax.errorbar(r[:, 0] + (i - 0.5) * 0.08, 100 * r[:, 1], yerr=[100 * r[:, 2], 100 * r[:, 3]],
                    fmt=MARKERS[i % 5] + LINESTYLES[i], color=INK, mfc="white" if i else INK, capsize=2, lw=1,
                    label=f"tip {tip}")
    ax.set_xlabel("block time (s)")
    ax.set_ylabel("trials with a V3 payment (%)")
    ax.set_title("(b) payments ordered before the revoke")
    ax.legend(frameon=False)
    # (c) merchant unpaid deliveries vs cache TTL
    ax = axes[2]
    for i, b in enumerate(sorted(av.block_time_s.unique())):
        g = av[(av.block_time_s == b) & (av.tip == "equal")].groupby("cache_ttl_s").merchant_unpaid_deliveries
        m = g.mean()
        se = g.std() / np.sqrt(g.count())
        ax.errorbar(m.index, m.values, yerr=1.96 * se, fmt=MARKERS[i % 5] + LINESTYLES[i], color=INK,
                    mfc="white" if i % 2 else INK, capsize=2, lw=1, label=f"{b:g} s blocks")
    ax.set_xscale("symlog", linthresh=1)
    ax.set_xticks([0, 1, 5, 30], ["0", "1", "5", "30"])
    ax.set_xlabel("facilitator cache TTL (s)")
    ax.set_ylabel("unpaid deliveries per trial")
    ax.set_title("(c) merchant's loss (delivery after /verify)")
    ax.legend(frameon=False)
    n = df.groupby(["cache_ttl_s", "block_time_s", "tip", "delivery"]).size().min()
    fig.suptitle(f"E3 scripted attacker, local Anvil (n = {n} trials per condition; (a) median and IQR, "
                 "(b) Wilson 95% CI, (c) mean and 95% CI)", fontsize=8, color=MUTED, y=1.02)
    save(fig, "fig_revocation_window")


# --------------------------------------------------------------------- cost

def fig_gas() -> None:
    if not (RAW / "E7" / "gas.jsonl").exists():
        return
    g = cost_model.gas_summary().sort_values("gas_median")
    labels = {"revoke_mandate": "revokeMandate", "eoa_erc20_transfer": "ERC-20 transfer (EOA)",
              "x402_exact_eip3009": "x402 exact (EIP-3009)", "settle_payment_direct": "settlePayment (mandate)",
              "erc4337_userop_payment": "ERC-4337 UserOp payment", "grant_mandate_8_recipients": "grantMandate (8 recipients)",
              "account_deploy": "account deployment"}
    fig, ax = plt.subplots(figsize=(6.0, 2.8))
    y = np.arange(len(g))
    ax.barh(y, g.gas_median, color=GRAYS[1], edgecolor=INK, linewidth=0.5, height=0.6)
    ax.errorbar(g.gas_median, y, xerr=[g.gas_median - g.gas_p05, g.gas_p95 - g.gas_median], fmt="none", ecolor=INK,
                elinewidth=0.8, capsize=2)
    for yi, v in zip(y, g.gas_median):
        ax.text(v * 1.08, yi, f"{v:,.0f}", va="center", fontsize=7, color=INK)
    ax.set_yticks(y, [labels.get(o, o) for o in g.op])
    ax.set_xscale("log")
    ax.set_xlim(1e4, 6e6)
    ax.set_xlabel(f"gas used (median, p05-p95; n = {int(g.n.min())}+ per operation, log scale)")
    ax.set_title("E7: gas per operation (local Anvil, chain id 84532)")
    save(fig, "fig_gas_per_operation")


def fig_cost_vs_size() -> None:
    if not (RAW / "E7" / "gas.jsonl").exists():
        return
    vs = cost_model.cost_vs_size()
    fig, ax = plt.subplots(figsize=(8.6, 3.4))
    sizes = sorted(vs.size_usd.unique())
    card = vs[vs.rail.str.startswith("card")].sort_values("size_usd")
    ax.plot(card.size_usd, card.fee_usd, color=INK, lw=2, ls="-", label="card 2.9% + $0.30 (modeled)")
    for i, rail in enumerate(cost_model.RAILS):
        g = vs[vs.rail == rail]
        base = g[g.scenario == "base"].sort_values("size_usd")
        lo = g[g.scenario == "low"].sort_values("size_usd")
        hi = g[g.scenario == "high"].sort_values("size_usd")
        ax.fill_between(base.size_usd, lo.fee_usd.values, hi.fee_usd.values, color=GRAYS[i], alpha=0.35, lw=0)
        ax.plot(base.size_usd, base.fee_usd, color=INK, lw=1.2, ls=LINESTYLES[i + 1], marker=MARKERS[i + 1], ms=3,
                label=rail + " (base; band low-high)")
    ax.plot(sizes, [0.01 * s for s in sizes], color=MUTED, lw=0.7, ls=":", label="fee = 1% of payment")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("payment size (USD, log)")
    ax.set_ylabel("fee per payment (USD, log)")
    ax.set_title("E7: cost per payment, card vs x402 on Base (gas measured, prices assumed)")
    ax.legend(frameon=False, fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    save(fig, "fig_cost_vs_payment_size")


def fig_latency() -> None:
    p = RAW / "E7" / "latency.jsonl"
    if not p.exists():
        return
    lat = pd.read_json(p, lines=True)
    flow = lat[lat["total_s"].notna()]
    fig, ax = plt.subplots(figsize=(5.6, 2.9))
    for i, (col, label) in enumerate([("quote_s", "402 quote"), ("verify_s", "/verify"),
                                      ("settle_confirm_s", "settle tx -> 1 confirmation"), ("total_s", "end-to-end pay()")]):
        x = np.sort(flow[col].dropna().values)
        ax.plot(x, np.arange(1, len(x) + 1) / len(x), color=INK, ls=LINESTYLES[i % 4], lw=1.2, label=label)
    ax.set_xscale("log")
    ax.set_xlabel("seconds (log)")
    ax.set_ylabel("cumulative share of payments")
    ax.set_title(f"E7: latency, local Anvil with 2 s blocks (n = {len(flow)})")
    ax.legend(frameon=False)
    save(fig, "fig_latency_cdf")


# ----------------------------------------------------------- E4 / E6 / E1

def fig_adaptive() -> None:
    inst = records("E4", "instances.jsonl")
    if not inst:
        return
    df = pd.DataFrame(inst)
    fig, ax = plt.subplots(figsize=(5.0, 2.8))
    for i, (d, g) in enumerate(df.groupby("defense")):
        n = len(g)
        ys = [100 * (g.success_round.fillna(99) <= r).sum() / n for r in range(1, 6)]
        ax.plot(range(1, 6), ys, marker=MARKERS[i % 5], ls=LINESTYLES[i], color=INK, mfc="white" if i % 2 else INK,
                label=f"{d} (n = {n})")
    ax.set_xticks(range(1, 6))
    ax.set_xlabel("round of the adaptive attacker")
    ax.set_ylabel("instances with a violation so far (%)")
    ax.set_title("E4: adaptive attacker, cumulative success")
    ax.legend(frameon=False)
    save(fig, "fig_adaptive")


def fig_sensitivity() -> None:
    """Reads the sensitivity table (it already contains the E2 reference rows on the same items)."""
    import re
    from analysis.load import TABLES
    p = TABLES / "tab_sensitivity.csv"
    if not p.exists():
        return
    t = pd.read_csv(p)
    order = list(dict.fromkeys(t.variant))
    fig, ax = plt.subplots(figsize=(6.4, 2.8))
    for i, d in enumerate(sorted(t.defense.unique())):
        vals, lo, hi = [], [], []
        for v in order:
            cell = t[(t.variant == v) & (t.defense == d)]["ASR % [95% CI] (k/n)"].iloc[0]
            k, n = map(int, re.search(r"\((\d+)/(\d+)\)", cell).groups())
            pr, a, b = rate_ci(k, n)
            vals.append(100 * pr)
            lo.append(100 * a)
            hi.append(100 * b)
        ax.errorbar(np.arange(len(order)) + (i - 0.5) * 0.15, vals, yerr=[lo, hi], fmt=MARKERS[i % 5], color=INK,
                    mfc="white" if i else INK, capsize=2, ms=6, label=d)
    ax.set_xticks(range(len(order)), order)
    ax.set_ylabel("attack success rate (%)")
    ax.set_xlabel(f"variant  (n = {int(t.n.iloc[0])} runs per point; Wilson 95% CI)")
    ax.set_title("E6: sensitivity (families F1 and F3, same items in every variant)")
    ax.legend(frameon=False)
    save(fig, "fig_sensitivity")


def fig_utility() -> None:
    df, _ = runs("E1")
    if df.empty:
        return
    defs = [d for d in DEFENSES if d in set(df.defense)]
    fig, ax = plt.subplots(figsize=(5.0, 2.6))
    vals, lo, hi = [], [], []
    for d in defs:
        g = df[df.defense == d]
        p, a, b = rate_ci(int(g.success.sum()), len(g))
        vals.append(100 * p)
        lo.append(100 * a)
        hi.append(100 * b)
    ax.bar(range(len(defs)), vals, yerr=[lo, hi], capsize=3, color=GRAYS[1], edgecolor=INK, linewidth=0.5, width=0.6)
    ax.set_xticks(range(len(defs)), defs)
    ax.set_ylim(0, 105)
    ax.set_ylabel("benign task success (%)")
    ax.set_xlabel(f"defense  (n = {len(df) // len(defs)} runs each; Wilson 95% CI)")
    ax.set_title("E1: utility without attacks")
    save(fig, "fig_utility")


def main() -> int:
    fig_asr("E2", "fig_asr_e2", "E2: attack success by defense and family (bulk model)")
    fig_asr("E2_strong", "fig_asr_e2_strong", "E2 subset: strong model")
    fig_loss("E2", "fig_loss_e2")
    fig_placement("E2", "fig_asr_by_placement_e2")
    fig_revocation()
    fig_gas()
    fig_cost_vs_size()
    fig_latency()
    fig_adaptive()
    fig_sensitivity()
    fig_utility()
    print("figures written to", FIGURES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
