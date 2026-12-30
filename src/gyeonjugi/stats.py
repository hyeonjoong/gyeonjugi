"""Statistics for comparing two setups on the same tasks. Standard library only.

Every task is a stratum. A cell is (passes, runs). Within a task the runs of two variants
are exchangeable if the change does nothing, and that is all the exact test assumes.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from functools import lru_cache
from statistics import NormalDist, fmean

Cell = tuple[int, int]
Strata = Sequence[tuple[Cell, Cell]]  # one (baseline cell, variant cell) per task


def z_for(level: float) -> float:
    """Two-sided normal critical value, 1.96 for 0.05."""
    return NormalDist().inv_cdf(1 - level / 2)


def wilson(passes: float, runs: int, level: float = 0.05) -> tuple[float, float]:
    """Wilson score interval for one proportion."""
    if runs <= 0:
        return 0.0, 1.0
    z, p = z_for(level), passes / runs
    mid = p + z * z / (2 * runs)
    half = z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs))
    scale = 1 + z * z / runs
    return max(0.0, (mid - half) / scale), min(1.0, (mid + half) / scale)


@lru_cache(maxsize=4096)
def _hypergeometric(n_a: int, n_b: int, total: int) -> tuple[int, tuple[float, ...]]:
    """Chance of each possible number of passes in B, given the passes in the task."""
    low, high = max(0, total - n_a), min(n_b, total)
    ways = math.comb(n_a + n_b, total)
    return low, tuple(math.comb(n_b, k) * math.comb(n_a, total - k) / ways for k in range(low, high + 1))


@lru_cache(maxsize=65536)
def _null(tables: tuple[tuple[int, int, int], ...]) -> tuple[int, tuple[float, ...]]:
    """Distribution of the variant's total passes when the change does nothing."""
    start, dist = 0, [1.0]
    for n_a, n_b, total in tables:
        low, pmf = _hypergeometric(n_a, n_b, total)
        new = [0.0] * (len(dist) + len(pmf) - 1)
        for i, x in enumerate(dist):
            for j, y in enumerate(pmf):
                new[i + j] += x * y
        start, dist = start + low, new
    return start, tuple(dist)


def exact_test(strata: Strata) -> float:
    """Two-sided exact stratified test (the exact conditional form of Cochran-Mantel-Haenszel).

    It is the permutation test that reshuffles variant labels within each task, computed in full.
    Outcomes at least as far from the expected number of passes as the observed one count as extreme.
    """
    used = [(a, b) for a, b in strata if a[1] and b[1]]
    if not used:
        return 1.0
    tables = tuple(sorted((a[1], b[1], a[0] + b[0]) for a, b in used))
    start, dist = _null(tables)
    expected = sum(nb * t / (na + nb) for na, nb, t in tables)
    gap = abs(sum(b[0] for _, b in used) - expected) - 1e-9
    return min(1.0, sum(p for i, p in enumerate(dist) if abs(start + i - expected) >= gap))


def difference(strata: Strata) -> float:
    """Mean over tasks of (variant pass rate - baseline pass rate). Every task weighs the same."""
    gaps = [b[0] / b[1] - a[0] / a[1] for a, b in strata if a[1] and b[1]]
    return fmean(gaps) if gaps else 0.0


def _restricted(x0: int, n0: int, x1: int, n1: int, delta: float) -> float:
    """Most likely baseline rate if the difference were exactly delta (bisection on the score)."""
    low, high = max(0.0, -delta), min(1.0, 1 - delta)

    def slope(p: float) -> float:
        q = p + delta
        s = 0.0
        for x, n, r in ((x0, n0, p), (x1, n1, q)):
            r = min(max(r, 1e-12), 1 - 1e-12)
            s += x / r - (n - x) / (1 - r)
        return s

    for _ in range(45):
        mid = (low + high) / 2
        if slope(mid) > 0:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def score_interval(strata: Strata, level: float = 0.05) -> tuple[float, float]:
    """Stratified Miettinen-Nurminen score interval for difference(), with equal task weights.

    Unlike a bootstrap it keeps a sensible width when every run of a task passes or fails.
    """
    used = [(a, b) for a, b in strata if a[1] and b[1]]
    if not used:
        return -1.0, 1.0
    z, d = z_for(level), difference(used)

    def outside(delta: float) -> bool:
        var = 0.0
        for (x0, n0), (x1, n1) in used:
            p = _restricted(x0, n0, x1, n1, delta)
            q = min(1.0, max(0.0, p + delta))
            n = n0 + n1
            var += (p * (1 - p) / n0 + q * (1 - q) / n1) * n / (n - 1)
        se = math.sqrt(max(var, 0.0)) / len(used)
        return abs(d - delta) > z * se + 1e-12

    ends = []
    for edge in (-1.0, 1.0):
        inside, out = d, edge
        for _ in range(40):
            mid = (inside + out) / 2
            if outside(mid):
                out = mid
            else:
                inside = mid
        ends.append(inside)
    return ends[0], ends[1]


def _quantile(ordered: Sequence[float], q: float) -> float:
    pos = q * (len(ordered) - 1)
    i = math.floor(pos)
    j = min(i + 1, len(ordered) - 1)
    return ordered[i] + (ordered[j] - ordered[i]) * (pos - i)


def _resampled_mean(values: Sequence[float], rng: random.Random) -> float:
    """Mean of a bootstrap sample. Its spread is widened by sqrt(n / (n - 1)), as plain resampling is too narrow for small n."""
    n, mean = len(values), fmean(values)
    return mean + (fmean(rng.choices(values, k=n)) - mean) * math.sqrt(n / (n - 1))


def cluster_bootstrap(gaps: Sequence[float], level: float = 0.05, draws: int = 4000, seed: int = 1) -> tuple[float, float]:
    """Interval for the mean difference if the tasks are a sample of a larger family of tasks."""
    rng = random.Random(seed)
    means = sorted(_resampled_mean(gaps, rng) for _ in range(draws))
    return max(-1.0, _quantile(means, level / 2)), min(1.0, _quantile(means, 1 - level / 2))


def ratio_bootstrap(pairs: Sequence[tuple[Sequence[float], Sequence[float]]], level: float = 0.05, draws: int = 2000, seed: int = 1) -> tuple[float, float, float] | None:
    """Relative change of a mean (cost, turns, seconds), with runs resampled within each task and variant.

    Returns (change, low, high), 0.10 meaning 10 percent more. None if a task has fewer than three runs on a side.
    """
    pairs = [(a, b) for a, b in pairs if a or b]
    if not pairs or any(len(a) < 3 or len(b) < 3 for a, b in pairs):
        return None
    base = sum(fmean(a) for a, _ in pairs)
    if base <= 0:
        return None
    rng = random.Random(seed)
    out = []
    for _ in range(draws):
        x = sum(_resampled_mean(a, rng) for a, _ in pairs)
        y = sum(_resampled_mean(b, rng) for _, b in pairs)
        out.append(max(y, 0.0) / max(x, base / 1000) - 1)
    out.sort()
    return sum(fmean(b) for _, b in pairs) / base - 1, _quantile(out, level / 2), _quantile(out, 1 - level / 2)


def holm(ps: Sequence[float]) -> list[float]:
    """Holm adjusted p values, in the order given."""
    out, worst = [0.0] * len(ps), 0.0
    for rank, i in enumerate(sorted(range(len(ps)), key=lambda i: ps[i])):
        worst = max(worst, min(1.0, (len(ps) - rank) * ps[i]))
        out[i] = worst
    return out


def runs_needed(rate: float, effect: float, level: float = 0.05, power: float = 0.8) -> int:
    """Total runs per variant to find a change of `effect` from `rate` (Fleiss, with continuity correction).

    If the change fits in both directions, the more expensive one is returned.
    """
    if not 0 < effect <= 1:
        raise ValueError("The effect must be above 0 and at most 1.")
    za, zb = z_for(level), NormalDist().inv_cdf(power)
    needs = []
    for other in (rate + effect, rate - effect):
        if -1e-9 <= other <= 1 + 1e-9:
            other = min(1.0, max(0.0, other))
            mid = (rate + other) / 2
            n = (za * math.sqrt(2 * mid * (1 - mid)) + zb * math.sqrt(rate * (1 - rate) + other * (1 - other))) ** 2 / effect**2
            needs.append(n / 4 * (1 + math.sqrt(1 + 4 / (n * effect))) ** 2)
    if not needs:
        raise ValueError(f"A change of {effect:.0%} does not fit around a pass rate of {rate:.0%}.")
    return math.ceil(max(needs) - 1e-9)


def simulated_power(tasks: int, runs: int, rate: float, other: float, level: float = 0.05, sims: int = 1000, seed: int = 1) -> float:
    """Share of simulated experiments in which exact_test() finds the change, at the same rates in every task."""
    rng = random.Random(seed)
    hits = 0
    for _ in range(sims):
        strata = [((sum(rng.random() < rate for _ in range(runs)), runs), (sum(rng.random() < other for _ in range(runs)), runs)) for _ in range(tasks)]
        hits += exact_test(strata) <= level
    return hits / sims
