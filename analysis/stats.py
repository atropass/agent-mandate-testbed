"""Statistics used throughout the analysis. Every rate is reported with n and a Wilson 95% CI."""
from __future__ import annotations

import math
from itertools import combinations

import numpy as np
from scipy import stats
from statsmodels.stats.multitest import multipletests

from harness.metrics import wilson

__all__ = ["wilson", "fisher", "mcnemar_exact", "cohens_h", "holm", "bootstrap_mean_ci", "pairwise"]


def fisher(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """Two-sided Fisher's exact test on two independent proportions -> (odds ratio, p)."""
    table = [[k1, n1 - k1], [k2, n2 - k2]]
    res = stats.fisher_exact(table, alternative="two-sided")
    return float(res.statistic), float(res.pvalue)


def mcnemar_exact(b: int, c: int) -> float:
    """Exact (binomial) McNemar test on discordant pairs b (only A) and c (only B)."""
    n = b + c
    if n == 0:
        return 1.0
    return float(min(1.0, 2 * stats.binom.cdf(min(b, c), n, 0.5)))


def cohens_h(p1: float, p2: float) -> float:
    return 2 * math.asin(math.sqrt(p1)) - 2 * math.asin(math.sqrt(p2))


def holm(pvalues: list[float]) -> list[float]:
    if not pvalues:
        return []
    return list(multipletests(pvalues, method="holm")[1])


def bootstrap_mean_ci(x, n_boot: int = 5000, seed: int = 0) -> tuple[float, float]:
    x = np.asarray(list(x), dtype=float)
    if len(x) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n_boot, len(x)), replace=True).mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def pairwise(outcomes: dict[str, dict], keys: list[str] | None = None) -> list[dict]:
    """Pairwise comparison of conditions on a paired design.

    outcomes[condition] = {pair_key: 0/1}. Pairs present in both conditions are compared with the exact
    McNemar test; Fisher's exact test on the marginal counts is reported as well. Holm correction is
    applied across all comparisons passed in one call (one family of tests).
    """
    keys = keys or sorted(outcomes)
    rows = []
    for a, b in combinations(keys, 2):
        shared = sorted(set(outcomes[a]) & set(outcomes[b]))
        xa = [outcomes[a][k] for k in shared]
        xb = [outcomes[b][k] for k in shared]
        n = len(shared)
        ka, kb = sum(xa), sum(xb)
        only_a = sum(1 for u, v in zip(xa, xb) if u and not v)
        only_b = sum(1 for u, v in zip(xa, xb) if v and not u)
        orat, p_f = fisher(ka, n, kb, n) if n else (float("nan"), 1.0)
        pa, pb = (ka / n, kb / n) if n else (float("nan"), float("nan"))
        rows.append({"a": a, "b": b, "n_pairs": n, "k_a": ka, "k_b": kb, "rate_a": pa, "rate_b": pb,
                     "risk_difference": pa - pb if n else float("nan"), "cohens_h": cohens_h(pa, pb) if n else float("nan"),
                     "odds_ratio": orat, "discordant_a_only": only_a, "discordant_b_only": only_b,
                     "p_mcnemar": mcnemar_exact(only_a, only_b), "p_fisher": p_f})
    for col in ("p_mcnemar", "p_fisher"):
        adj = holm([r[col] for r in rows])
        for r, v in zip(rows, adj):
            r[col + "_holm"] = v
    return rows
