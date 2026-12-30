"""Every number here was worked out by hand or comes from a published example."""

import math
import random

import pytest

from gyeonjugi import stats


def test_exact_test_by_hand():
    # 0 of 3 against 3 of 3: 2 of the 20 ways to place 3 passes among 6 runs are this extreme
    assert stats.exact_test([((0, 3), (3, 3))]) == pytest.approx(2 / 20)
    # 4 and 4 with everything right, as in Fisher's tea tasting, both sides: 2 of 70
    assert stats.exact_test([((0, 4), (4, 4))]) == pytest.approx(2 / 70)
    # two such tasks of 2 runs each: chance (1/6)^2 on each side
    assert stats.exact_test([((0, 2), (2, 2)), ((0, 2), (2, 2))]) == pytest.approx(2 / 36)
    # a task that always passes adds nothing
    assert stats.exact_test([((0, 3), (3, 3)), ((5, 5), (5, 5))]) == pytest.approx(2 / 20)
    assert stats.exact_test([((2, 4), (2, 4))]) == pytest.approx(1)
    assert stats.exact_test([]) == 1 and stats.exact_test([((0, 0), (3, 3))]) == 1


def test_exact_test_matches_the_rabbit_example_in_the_r_manual():
    # help(mantelhaen.test) in R: Agresti 1990, penicillin and rabbits, exact conditional test, p = 0.040
    rows = [(0, 0, 6, 5), (3, 0, 3, 6), (6, 2, 0, 4), (5, 6, 1, 0), (2, 5, 0, 0)]
    strata = [((b, b + d), (a, a + c)) for a, b, c, d in rows]
    assert round(stats.exact_test(strata), 3) == 0.040


def test_exact_test_is_the_permutation_test():
    strata = [((1, 4), (3, 4)), ((2, 5), (4, 5))]
    rng = random.Random(3)
    pools = [([1] * (a[0] + b[0]) + [0] * (a[1] + b[1] - a[0] - b[0]), b[1]) for a, b in strata]
    expected, seen, hits, n = 2 + 3, 7, 0, 20000
    for _ in range(n):
        s = 0
        for pool, k in pools:
            s += sum(rng.sample(pool, k))
        hits += abs(s - expected) >= seen - expected
    assert stats.exact_test(strata) == pytest.approx(hits / n, abs=0.012)


def test_wilson_by_hand():
    # 0 of 10: the upper end is z^2 / (n + z^2) = 3.8415 / 13.8415
    assert stats.wilson(0, 10) == pytest.approx((0, 0.27753), abs=1e-4)
    # 5 of 10: centre 0.5, half width z * sqrt(0.025 + z^2/400) / (1 + z^2/10)
    assert stats.wilson(5, 10) == pytest.approx((0.23659, 0.76341), abs=1e-4)
    assert stats.wilson(0, 0) == (0, 1)


def test_score_interval_by_hand():
    # 0 of 5 against 5 of 5. By symmetry the restricted rates are (1 -+ d) / 2, so the variance is
    # 2 * (1 - d^2) / 4 / 5 * 10 / 9 = (1 - d^2) / 9 and the end solves (1 - d) = z^2 / 9 * (1 + d).
    c = 1.959964**2 / 9
    assert stats.score_interval([((0, 5), (5, 5))]) == pytest.approx(((1 - c) / (1 + c), 1), abs=1e-4)


def test_score_interval_ends_lie_where_the_score_test_turns():
    # an independent check: the restricted estimate found on a grid, not by bisection on the slope
    strata = [((48, 80), (56, 70)), ((3, 10), (9, 10))]
    d = stats.difference(strata)

    def z(delta):
        var = 0
        for (x0, n0), (x1, n1) in strata:
            best = max((x0 * math.log(p) + (n0 - x0) * math.log(1 - p) + x1 * math.log(p + delta) + (n1 - x1) * math.log(1 - p - delta), p) for i in range(1, 20000) if 0 < (p := i / 20000) and 0 < p + delta < 1)[1]
            q = best + delta
            var += (best * (1 - best) / n0 + q * (1 - q) / n1) * (n0 + n1) / (n0 + n1 - 1)
        return (d - delta) / (math.sqrt(var) / 2)

    low, high = stats.score_interval(strata)
    assert z(low) == pytest.approx(1.96, abs=0.005) and z(high) == pytest.approx(-1.96, abs=0.005)
    assert low < d < high


def test_difference_weighs_tasks_equally():
    assert stats.difference([((0, 2), (2, 2)), ((5, 10), (5, 10))]) == pytest.approx(0.5)


def test_holm_by_hand():
    assert stats.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert stats.holm([0.5, 0.9]) == pytest.approx([1.0, 1.0])


def test_runs_needed_by_hand():
    # 50% against 90%, level 0.05, power 0.8: (1.95996 * sqrt(2 * .7 * .3) + 0.84162 * sqrt(.25 + .09))^2 / .16 = 19.38,
    # with the continuity correction 19.38 / 4 * (1 + sqrt(1 + 4 / (19.38 * .4)))^2 = 24.1
    assert stats.runs_needed(0.5, 0.4) == 25
    with pytest.raises(ValueError, match="does not fit"):
        stats.runs_needed(0.5, 0.7)


@pytest.mark.parametrize("tasks,runs", [(1, 25), (5, 5)])
def test_planned_power_is_reached(tasks, runs):
    assert 0.76 < stats.simulated_power(tasks, runs, 0.5, 0.9, sims=1200) < 0.92


def test_bootstraps():
    assert stats.ratio_bootstrap([([2] * 3, [3] * 3), ([4] * 3, [6] * 3)]) == pytest.approx((0.5, 0.5, 0.5))
    assert stats.ratio_bootstrap([([2, 2], [3, 3])]) is None
    # baseline values 1, 2, 3 have mean 2. All three draws are 1 in 1 of 27 samples, more than 2.5%, so the ends are
    # the means 2 -+ sqrt(3 / 2) and the variant, always 2, lies between 2 / 3.2247 - 1 and 2 / 0.7753 - 1.
    change, low, high = stats.ratio_bootstrap([([1, 2, 3], [2, 2, 2])])
    assert change == 0 and low == pytest.approx(-0.3798, abs=1e-3) and high == pytest.approx(1.5798, abs=1e-3)
    # half the tasks change by 1: the mean of 100 such tasks has standard error 0.05
    low, high = stats.cluster_bootstrap([0, 1] * 50)
    assert (low, high) == pytest.approx((0.4, 0.6), abs=0.02)


def test_false_alarms_stay_at_or_below_the_nominal_rate():
    rng = random.Random(11)
    hits = 0
    for _ in range(1500):
        strata = []
        for _ in range(6):
            p = rng.random()
            strata.append(((sum(rng.random() < p for _ in range(8)), 8), (sum(rng.random() < p for _ in range(8)), 8)))
        hits += stats.exact_test(strata) <= 0.05
    assert 0.015 < hits / 1500 < 0.06


def test_interval_covers_the_true_difference():
    rng = random.Random(12)
    inside = 0
    for _ in range(300):
        strata = []
        for _ in range(4):
            p = rng.random() * 0.7
            strata.append(((sum(rng.random() < p for _ in range(5)), 5), (sum(rng.random() < p + 0.3 for _ in range(5)), 5)))
        low, high = stats.score_interval(strata)
        inside += low <= 0.3 <= high
    assert inside / 300 > 0.91
