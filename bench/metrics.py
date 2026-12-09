"""Metrics fixed in EVAL_PROTOCOL.md section 5. Pure functions on plain lists, easy to test by hand."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np


def accuracy(y_true: Sequence, y_pred: Sequence) -> float:
    t, p = np.asarray(y_true, dtype=object), np.asarray(y_pred, dtype=object)
    return float((t == p).mean()) if len(t) else float("nan")


def per_class_prf(y_true: Sequence, y_pred: Sequence, labels: Sequence | None = None) -> dict:
    t, p = np.asarray(y_true, dtype=object), np.asarray(y_pred, dtype=object)
    labels = list(labels) if labels is not None else sorted(set(t.tolist()) | set(p.tolist()), key=str)
    out = {}
    for c in labels:
        tp = int(((p == c) & (t == c)).sum())
        fp = int(((p == c) & (t != c)).sum())
        fn = int(((p != c) & (t == c)).sum())
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        out[c] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn}
    return out


def macro_f1(y_true: Sequence, y_pred: Sequence, labels: Sequence | None = None) -> float:
    """Mean F1 over `labels` (default: labels present in y_true, so absent classes don't add zeros)."""
    labels = list(labels) if labels is not None else sorted(set(y_true), key=str)
    prf = per_class_prf(y_true, y_pred, labels)
    return float(np.mean([prf[c]["f1"] for c in labels])) if labels else float("nan")


def balanced_accuracy(y_true: Sequence, y_pred: Sequence, labels: Sequence | None = None) -> float:
    """Mean recall over the true classes. A prediction outside `labels` (e.g. 'needs review') is wrong."""
    labels = list(labels) if labels is not None else sorted(set(y_true), key=str)
    prf = per_class_prf(y_true, y_pred, labels)
    return float(np.mean([prf[c]["recall"] for c in labels]))


def risk_coverage(correct: Sequence[bool], confidence: Sequence[float]) -> list[dict]:
    """For each threshold (each distinct confidence), the share auto-decided and their accuracy."""
    c = np.asarray(correct, dtype=float)
    s = np.asarray(confidence, dtype=float)
    out = []
    for thr in sorted(set(s.tolist()), reverse=True):
        keep = s >= thr
        out.append({"threshold": thr, "coverage": float(keep.mean()), "accuracy": float(c[keep].mean())})
    return out


def pick_threshold(correct: Sequence[bool], confidence: Sequence[float], target_accuracy: float) -> float | None:
    """Lowest threshold (= highest coverage) whose accuracy on these items is >= target. Use on DEV only."""
    ok = [r for r in risk_coverage(correct, confidence) if r["accuracy"] >= target_accuracy]
    return min(r["threshold"] for r in ok) if ok else None


def expected_calibration_error(correct: Sequence[bool], confidence: Sequence[float], n_bins: int = 10) -> float:
    c = np.asarray(correct, dtype=float)
    s = np.clip(np.asarray(confidence, dtype=float), 0, 1)
    bins = np.minimum((s * n_bins).astype(int), n_bins - 1)
    ece = 0.0
    for b in range(n_bins):
        m = bins == b
        if m.any():
            ece += m.mean() * abs(c[m].mean() - s[m].mean())
    return float(ece)


def evidence_overlap(pred: Sequence[Sequence[int]], gold: Sequence[Sequence[int]]) -> dict:
    """Micro precision/recall of cited sentence ids against the experts' ids."""
    tp = fp = fn = 0
    for p, g in zip(pred, gold):
        p, g = set(p), set(g)
        tp += len(p & g)
        fp += len(p - g)
        fn += len(g - p)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": prec, "recall": rec, "f1": 2 * prec * rec / (prec + rec) if prec + rec else 0.0}
