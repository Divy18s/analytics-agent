"""Statistics fixed in EVAL_PROTOCOL.md section 6.

- Cluster bootstrap CI: resample whole patients, because criteria/pairs of one patient are correlated.
- Paired cluster bootstrap for the difference between two systems on the same items.
- Exact McNemar test on per-item correctness.
- Holm correction across the pre-registered primary comparisons.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
from scipy.stats import binomtest

BOOTSTRAP_RESAMPLES, BOOTSTRAP_SEED = 2000, 20261209

Metric = Callable[[np.ndarray, np.ndarray], float]


def _cluster_index(clusters: Sequence) -> list[np.ndarray]:
    clusters = np.asarray(clusters, dtype=object)
    _, inv = np.unique(clusters.astype(str), return_inverse=True)
    return [np.flatnonzero(inv == k) for k in range(inv.max() + 1)]


def _resample_indices(groups: list[np.ndarray], rng: np.random.Generator) -> np.ndarray:
    pick = rng.integers(0, len(groups), size=len(groups))
    return np.concatenate([groups[i] for i in pick])


def cluster_bootstrap_ci(metric: Metric, y_true: Sequence, y_pred: Sequence, clusters: Sequence,
                         n: int = BOOTSTRAP_RESAMPLES, seed: int = BOOTSTRAP_SEED,
                         alpha: float = 0.05) -> dict:
    """Point estimate + percentile CI of metric(y_true, y_pred), resampling clusters."""
    t, p = np.asarray(y_true, dtype=object), np.asarray(y_pred, dtype=object)
    groups = _cluster_index(clusters)
    rng = np.random.default_rng(seed)
    stats = np.empty(n)
    for i in range(n):
        idx = _resample_indices(groups, rng)
        stats[i] = metric(t[idx], p[idx])
    lo, hi = np.nanpercentile(stats, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return {"estimate": float(metric(t, p)), "ci_low": float(lo), "ci_high": float(hi),
            "n_items": len(t), "n_clusters": len(groups)}


def paired_bootstrap_diff(metric: Metric, y_true: Sequence, pred_a: Sequence, pred_b: Sequence,
                          clusters: Sequence, n: int = BOOTSTRAP_RESAMPLES, seed: int = BOOTSTRAP_SEED,
                          alpha: float = 0.05) -> dict:
    """CI of metric(A) - metric(B) on the same items, using the same resample for both systems."""
    t = np.asarray(y_true, dtype=object)
    a, b = np.asarray(pred_a, dtype=object), np.asarray(pred_b, dtype=object)
    groups = _cluster_index(clusters)
    rng = np.random.default_rng(seed)
    diffs = np.empty(n)
    for i in range(n):
        idx = _resample_indices(groups, rng)
        diffs[i] = metric(t[idx], a[idx]) - metric(t[idx], b[idx])
    lo, hi = np.nanpercentile(diffs, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return {"diff": float(metric(t, a) - metric(t, b)), "ci_low": float(lo), "ci_high": float(hi),
            "excludes_zero": bool(lo > 0 or hi < 0)}


def mcnemar_exact(correct_a: Sequence[bool], correct_b: Sequence[bool]) -> dict:
    """Exact two-sided McNemar test. b = A right & B wrong, c = A wrong & B right."""
    a, b_ = np.asarray(correct_a, dtype=bool), np.asarray(correct_b, dtype=bool)
    b = int((a & ~b_).sum())
    c = int((~a & b_).sum())
    p = 1.0 if b + c == 0 else float(binomtest(min(b, c), b + c, 0.5).pvalue)
    return {"a_only_correct": b, "b_only_correct": c, "p_value": p}


def holm(pvalues: dict[str, float], alpha: float = 0.05) -> dict[str, dict]:
    """Holm-Bonferroni step-down. Returns adjusted p and reject flag per hypothesis."""
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    out, running = {}, 0.0
    for rank, (name, p) in enumerate(items):
        adj = min(1.0, max(running, (m - rank) * p))
        running = adj
        out[name] = {"p": p, "p_adjusted": adj, "reject": adj < alpha}
    return out


def majority_vote(runs: Sequence[Sequence]) -> list:
    """Per-item majority answer across repeated runs (ties -> answer of the first run)."""
    out = []
    for answers in zip(*runs):
        vals, counts = np.unique(np.asarray(answers, dtype=str), return_counts=True)
        best = vals[counts == counts.max()]
        out.append(answers[0] if str(answers[0]) in best else best[0])
    return out


def consistency(runs: Sequence[Sequence]) -> float:
    """Share of items that got the same answer in every run."""
    return float(np.mean([len(set(map(str, a))) == 1 for a in zip(*runs)]))
