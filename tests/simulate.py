"""Check the error rates by simulation. Not part of the test run: python tests/simulate.py (a few minutes)"""

import random

from gyeonjugi import stats

rng = random.Random(2026)
SIMS = 4000
DRAWS = 400


def cell(p, n):
    return sum(rng.random() < p for _ in range(n)), n


def add(a, b):
    return a[0] + b[0], a[1] + b[1]


def rates(tasks):
    return [rng.uniform(0.1, 0.9) for _ in range(tasks)]


print("False alarms when nothing differs, nominal 5%")
for tasks, runs in ((1, 10), (4, 5), (10, 5), (20, 10)):
    hits = sum(stats.exact_test([(cell(p, runs), cell(p, runs)) for p in rates(tasks)]) <= 0.05 for _ in range(SIMS))
    print(f"  one look, {tasks} tasks, {runs} runs: {hits / SIMS:.1%}")
hits = 0
for _ in range(SIMS):
    ps = rates(6)
    first = [(cell(p, 8), cell(p, 8)) for p in ps]
    second = [(add(a, cell(p, 8)), add(b, cell(p, 8))) for (a, b), p in zip(first, ps, strict=True)]
    hits += stats.exact_test(first) <= 0.025 or stats.exact_test(second) <= 0.025
print(f"  two looks, 6 tasks, 8 then 16 runs: {hits / SIMS:.1%}")
hits = 0
for _ in range(SIMS):
    ps = rates(6)
    base = [cell(p, 10) for p in ps]
    hits += min(stats.holm([stats.exact_test([(a, cell(p, 10)) for a, p in zip(base, ps, strict=True)]) for _ in range(3)])) <= 0.05
print(f"  three variants against one baseline: {hits / SIMS:.1%}")

print("How often the 95% interval holds the true difference of 20 points")
for tasks, runs in ((1, 10), (4, 5), (10, 3), (10, 10)):
    inside = 0
    for _ in range(SIMS):
        low, high = stats.score_interval([(cell(p, runs), cell(p + 0.2, runs)) for p in (rng.uniform(0, 0.8) for _ in range(tasks))])
        inside += low <= 0.2 <= high
    print(f"  score interval, {tasks} tasks, {runs} runs: {inside / SIMS:.1%}")
for tasks in (4, 10, 20):
    inside = 0
    for _ in range(SIMS):
        gaps = []
        for _ in range(tasks):
            p, d = rng.uniform(0.3, 0.6), rng.uniform(0, 0.4)
            gaps.append(cell(p + d, 5)[0] / 5 - cell(p, 5)[0] / 5)
        low, high = stats.cluster_bootstrap(gaps, draws=DRAWS, seed=rng.random())
        inside += low <= 0.2 <= high
    print(f"  bootstrap over tasks, {tasks} tasks: {inside / SIMS:.1%}")
for runs in (3, 5, 10):
    inside = 0
    for _ in range(SIMS):
        means = [rng.uniform(1, 3) for _ in range(4)]
        pairs = [([rng.lognormvariate(0, 0.4) * m for _ in range(runs)], [rng.lognormvariate(0, 0.4) * m * 1.1 for _ in range(runs)]) for m in means]
        low, high = stats.ratio_bootstrap(pairs, draws=DRAWS, seed=rng.random())[1:]
        inside += low <= 0.1 <= high
    print(f"  cost change, 4 tasks, {runs} runs: {inside / SIMS:.1%}")

print("Chance of finding a change, planned for 80%")
for rate, other, tasks in ((0.5, 0.7, 5), (0.5, 0.9, 5), (0.8, 0.5, 5)):
    runs = -(-stats.runs_needed(rate, round(abs(other - rate), 9)) // tasks)
    print(f"  {rate:.0%} against {other:.0%}, {tasks} tasks, {runs} runs: {stats.simulated_power(tasks, runs, rate, other, sims=SIMS):.0%}")
