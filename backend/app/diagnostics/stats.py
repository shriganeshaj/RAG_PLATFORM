"""Small, dependency-light statistics used by the read models and the regression rules.

No scipy: the only test needed is a rank-sum comparison of two latency samples, which is a few
lines and fully deterministic, so the "is this regression real or noise?" decision can be unit-tested
with fixed samples.
"""
from __future__ import annotations

import math
from typing import Iterable, Optional, Sequence

import numpy as np


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    if not len(values):
        return None
    return round(float(np.percentile(np.asarray(values, dtype=float), q)), 2)


def summary(values: Iterable[float]) -> dict:
    arr = [float(v) for v in values if v is not None and v == v]
    if not arr:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "p99": None, "max": None}
    a = np.asarray(arr, dtype=float)
    return {
        "n": int(a.size), "mean": round(float(a.mean()), 2),
        "p50": round(float(np.percentile(a, 50)), 2), "p95": round(float(np.percentile(a, 95)), 2),
        "p99": round(float(np.percentile(a, 99)), 2), "max": round(float(a.max()), 2),
    }


def rate(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def mann_whitney_p(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    """Two-sided p-value for "a and b come from the same distribution" (normal approximation with tie
    correction). None when either sample is too small for the approximation to mean anything (< 8).

    Rank-based on purpose: latency is heavy-tailed, and a mean-difference test would flag a single
    outlier as a regression."""
    n1, n2 = len(a), len(b)
    if n1 < 8 or n2 < 8:
        return None
    combined = np.concatenate([np.asarray(a, dtype=float), np.asarray(b, dtype=float)])
    order = np.argsort(combined, kind="mergesort")
    sorted_vals = combined[order]
    ranks = np.empty(combined.size, dtype=float)
    # average ranks over ties
    i = 0
    tie_term = 0.0
    n = combined.size
    while i < n:
        j = i
        while j + 1 < n and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        ranks[order[i:j + 1]] = avg
        t = j - i + 1
        if t > 1:
            tie_term += t ** 3 - t
        i = j + 1
    r1 = float(ranks[:n1].sum())
    u1 = r1 - n1 * (n1 + 1) / 2.0
    mu = n1 * n2 / 2.0
    var = n1 * n2 / 12.0 * ((n + 1) - tie_term / (n * (n - 1)))
    if var <= 0:
        return 1.0     # every value identical: no evidence of any difference
    z = (u1 - mu) / math.sqrt(var)
    return round(math.erfc(abs(z) / math.sqrt(2.0)), 6)


def bootstrap_ci(values: Sequence[float], n_boot: int = 2000, alpha: float = 0.05, seed: int = 7) -> Optional[tuple[float, float, float]]:
    """(mean, lo, hi) percentile bootstrap, seeded so a report is reproducible."""
    if not len(values):
        return None
    rng = np.random.default_rng(seed)
    a = np.asarray(values, dtype=float)
    means = rng.choice(a, size=(n_boot, a.size), replace=True).mean(axis=1)
    return (round(float(a.mean()), 4), round(float(np.percentile(means, 100 * alpha / 2)), 4),
            round(float(np.percentile(means, 100 * (1 - alpha / 2))), 4))


def paired_delta_ci(a: Sequence[float], b: Sequence[float], n_boot: int = 2000, alpha: float = 0.05, seed: int = 11) -> Optional[dict]:
    """Paired difference b - a with a bootstrap CI; `significant` iff the CI excludes 0. Requires the
    same questions on both sides (the caller pairs them by id)."""
    if len(a) != len(b) or not len(a):
        return None
    n_boot = max(n_boot, min(40000, int(20 / alpha)))       # a tail quantile at a small alpha needs more resamples
    d = np.asarray(b, dtype=float) - np.asarray(a, dtype=float)
    rng = np.random.default_rng(seed)
    means = rng.choice(d, size=(n_boot, d.size), replace=True).mean(axis=1)
    lo, hi = float(np.percentile(means, 100 * alpha / 2)), float(np.percentile(means, 100 * (1 - alpha / 2)))
    return {"n": int(d.size), "delta": round(float(d.mean()), 4), "ci_lo": round(lo, 4), "ci_hi": round(hi, 4),
            "significant": bool(lo > 0 or hi < 0)}
