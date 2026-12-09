"""The statistics code is checked against hand-computed answers and by simulation."""
import numpy as np
import pytest

from bench import metrics as M
from bench import stats as S


# ---------- metrics on tiny hand examples ----------

def test_accuracy_and_balanced_accuracy():
    t = ["e", "e", "e", "e", "x", "x"]
    p = ["e", "e", "e", "x", "x", "e"]
    assert M.accuracy(t, p) == pytest.approx(4 / 6)
    # recall(e) = 3/4, recall(x) = 1/2 -> mean 0.625
    assert M.balanced_accuracy(t, p) == pytest.approx(0.625)


def test_needs_review_counts_as_wrong():
    t = ["e", "x"]
    p = ["needs review", "x"]
    assert M.balanced_accuracy(t, p, labels=["e", "x"]) == pytest.approx(0.5)


def test_macro_f1_hand_example():
    t = ["a", "a", "b", "b"]
    p = ["a", "b", "b", "b"]
    # a: P=1, R=.5, F1=2/3 ; b: P=2/3, R=1, F1=.8 -> mean 0.7333
    assert M.macro_f1(t, p) == pytest.approx((2 / 3 + 0.8) / 2)


def test_ece_zero_when_perfectly_calibrated():
    correct = [1] * 9 + [0] * 1
    conf = [0.9] * 10
    assert M.expected_calibration_error(correct, conf) == pytest.approx(0.0, abs=1e-12)


def test_risk_coverage_and_threshold():
    correct = [1, 1, 1, 0]
    conf = [0.9, 0.8, 0.7, 0.6]
    rc = M.risk_coverage(correct, conf)
    assert rc[0] == {"threshold": 0.9, "coverage": 0.25, "accuracy": 1.0}
    assert rc[-1]["coverage"] == 1.0 and rc[-1]["accuracy"] == 0.75
    assert M.pick_threshold(correct, conf, 0.95) == 0.7       # covers 75% at 100% accuracy


def test_evidence_overlap():
    r = M.evidence_overlap([[0, 1], [2]], [[0], [2, 3]])
    assert r["precision"] == pytest.approx(2 / 3) and r["recall"] == pytest.approx(2 / 3)


# ---------- tests with known statistical answers ----------

def test_mcnemar_exact_known_value():
    a = [True] * 10 + [True] * 5
    b = [False] * 10 + [True] * 5
    r = S.mcnemar_exact(a, b)
    assert (r["a_only_correct"], r["b_only_correct"]) == (10, 0)
    assert r["p_value"] == pytest.approx(2 * 0.5 ** 10)      # 0.001953


def test_mcnemar_no_discordant_pairs():
    assert S.mcnemar_exact([True, False], [True, False])["p_value"] == 1.0


def test_holm_known_example():
    r = S.holm({"h1": 0.01, "h2": 0.04, "h3": 0.03})
    assert r["h1"]["p_adjusted"] == pytest.approx(0.03)
    assert r["h3"]["p_adjusted"] == pytest.approx(0.06)
    assert r["h2"]["p_adjusted"] == pytest.approx(0.06)       # monotone step-down
    assert [r[h]["reject"] for h in ("h1", "h2", "h3")] == [True, False, False]


def test_bootstrap_degenerate_and_reproducible():
    t = ["e"] * 20
    r = S.cluster_bootstrap_ci(M.accuracy, t, t, clusters=range(20), n=200)
    assert r["ci_low"] == r["ci_high"] == 1.0
    p = ["e"] * 15 + ["x"] * 5
    r1 = S.cluster_bootstrap_ci(M.accuracy, t, p, clusters=range(20), n=300, seed=1)
    r2 = S.cluster_bootstrap_ci(M.accuracy, t, p, clusters=range(20), n=300, seed=1)
    assert r1 == r2


def test_paired_diff_identical_systems_is_zero():
    t = ["e", "x"] * 10
    r = S.paired_bootstrap_diff(M.accuracy, t, t, t, clusters=range(20), n=200)
    assert r["diff"] == 0 and r["ci_low"] == 0 and r["ci_high"] == 0 and not r["excludes_zero"]


def test_cluster_bootstrap_ci_covers_truth_about_95_percent():
    """Simulation: 40 patients x 8 correlated items, true accuracy 0.8. The 95% CI should
    contain 0.8 in roughly 95% of simulated datasets (we accept 88-99% for 200 simulations)."""
    rng = np.random.default_rng(0)
    hits, sims = 0, 200
    for _ in range(sims):
        patient_skill = rng.beta(8, 2, size=40)          # mean 0.8, varies by patient -> clustering
        correct, clusters = [], []
        for pid, q in enumerate(patient_skill):
            correct += list(rng.random(8) < q)
            clusters += [pid] * 8
        y = ["ok"] * len(correct)
        yhat = ["ok" if c else "no" for c in correct]
        r = S.cluster_bootstrap_ci(M.accuracy, y, yhat, clusters, n=400, seed=int(rng.integers(1e9)))
        hits += r["ci_low"] <= 0.8 <= r["ci_high"]
    assert 0.88 <= hits / sims <= 0.99, hits / sims


def test_naive_bootstrap_would_be_too_narrow():
    """Why we cluster: ignoring patients gives a narrower (over-confident) CI on correlated data."""
    rng = np.random.default_rng(1)
    skill = rng.beta(2, 2, size=30)
    correct, clusters = [], []
    for pid, q in enumerate(skill):
        correct += list(rng.random(10) < q)
        clusters += [pid] * 10
    y = ["ok"] * len(correct)
    yhat = ["ok" if c else "no" for c in correct]
    clustered = S.cluster_bootstrap_ci(M.accuracy, y, yhat, clusters, n=1000)
    naive = S.cluster_bootstrap_ci(M.accuracy, y, yhat, range(len(y)), n=1000)
    assert (clustered["ci_high"] - clustered["ci_low"]) > (naive["ci_high"] - naive["ci_low"])


def test_majority_vote_and_consistency():
    runs = [["a", "b", "c"], ["a", "c", "c"], ["a", "b", "d"]]
    assert S.majority_vote(runs) == ["a", "b", "c"]
    assert S.consistency(runs) == pytest.approx(1 / 3)
