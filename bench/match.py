"""Compare a system's answer table with the gold result.

strict  = BIRD's execution accuracy: the SET of result rows must be identical
          (column order matters, row order does not).
lenient = every gold column must appear in the answer (same values, same rows), extra columns allowed,
          any column order. Useful for table-returning systems that add helper columns
          (e.g. a group label next to the value). Always reported next to strict, never instead of it.
Numbers are compared after rounding to 4 decimals; 1 and 1.0 are equal.
"""
from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Sequence


def _norm(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int,)):
        return v
    if isinstance(v, float):
        if math.isnan(v):
            return None
        r = round(v, 4)
        return int(r) if r.is_integer() else r
    try:                                     # numpy scalars, Decimals, numeric strings stay strings
        import numpy as np
        if isinstance(v, np.generic):
            return _norm(v.item())
    except ImportError:
        pass
    if isinstance(v, bytes):
        v = v.decode("utf-8", errors="replace")
    return str(v).strip()


def norm_rows(rows: Sequence[Sequence]) -> list[tuple]:
    return [tuple(_norm(v) for v in r) for r in rows]


def strict_match(pred: Sequence[Sequence], gold: Sequence[Sequence]) -> bool:
    return set(norm_rows(pred)) == set(norm_rows(gold))


def lenient_match(pred: Sequence[Sequence], gold: Sequence[Sequence], max_combos: int = 2000) -> bool:
    p, g = norm_rows(pred), norm_rows(gold)
    if set(p) == set(g):
        return True
    if not g:
        return not p
    if not p:
        return False
    ng, np_ = len(g[0]), len(p[0])
    if np_ < ng:
        return False
    gcols = [Counter(r[j] for r in g) for j in range(ng)]
    pcols = [Counter(r[j] for r in p) for j in range(np_)]
    gset = [set(c) for c in gcols]
    # candidate answer columns for each gold column: same set of distinct values
    cands = [[k for k in range(np_) if set(pcols[k]) == gset[j]] for j in range(ng)]
    if any(not c for c in cands):
        return False
    target = set(g)
    for n, combo in enumerate(itertools.product(*cands)):
        if n >= max_combos:
            break
        if len(set(combo)) < len(combo):
            continue
        if {tuple(r[k] for k in combo) for r in p} == target:
            return True
    return False
