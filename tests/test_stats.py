import math

from analysis.stats import bootstrap_mean_ci, cohens_h, fisher, holm, mcnemar_exact, pairwise, wilson


def test_known_values():
    assert [round(v, 3) for v in wilson(72, 72)] == [0.949, 1.0]
    orat, p = fisher(10, 20, 2, 20)
    assert round(p, 4) == 0.0138
    assert mcnemar_exact(0, 0) == 1.0 and round(mcnemar_exact(0, 6), 4) == 0.0312
    assert cohens_h(0.5, 0.5) == 0 and round(cohens_h(1.0, 0.0), 4) == round(math.pi, 4)
    assert holm([0.01, 0.04, 0.03]) == [0.03, 0.06, 0.06]
    lo, hi = bootstrap_mean_ci([1, 1, 1, 1])
    assert lo == hi == 1


def test_pairwise_uses_shared_pairs_only():
    out = pairwise({"D1": {"x": 1, "y": 1, "z": 0}, "D3": {"x": 0, "y": 0, "w": 1}})
    (row,) = out
    assert row["n_pairs"] == 2 and row["k_a"] == 2 and row["k_b"] == 0 and row["discordant_a_only"] == 2
    assert row["p_mcnemar"] == 0.5 and row["p_mcnemar_holm"] == 0.5
