"""Turn the finished runs into a verdict a person can act on."""

from __future__ import annotations

import json
import math
from html import escape
from statistics import fmean

from . import stats
from .config import Config, ConfigError
from .runner import Store, timed_out

CLUSTER_MIN = 10  # with fewer tasks the bootstrap over tasks is too narrow
TITLE = "<title>gyeonjugi report</title>"
MEASURES = (("cost", "cost"), ("turns", "turns"), ("seconds", "time"))


def take_look(cfg: Config, finished: int) -> int:
    """Record that a verdict was read at this number of runs. Returns which look this is.

    Reading results, adding runs and reading again raises the chance of a false alarm,
    so the error rate is split over the looks that were planned.
    """
    file = cfg.results / "looks.json"
    plan = {"alpha": cfg.alpha, "looks": cfg.looks}
    try:
        state = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {**plan, "seen": []}
        before = {k: state[k] for k in plan}
        state["seen"] = list(state["seen"])
    except (ValueError, KeyError, TypeError):
        raise ConfigError(f"{file.name} in the results folder is damaged, so it is not known how often these results were read. Use a new results folder.") from None
    if before != plan:
        raise ConfigError(f"alpha and looks were {state['alpha']} and {state['looks']} when these results were first read. They cannot change afterwards.")
    if finished not in state["seen"]:
        state["seen"].append(finished)
        file.write_text(json.dumps(state), encoding="utf-8")
    return state["seen"].index(finished) + 1


def analyse(cfg: Config, store: Store, look: int = 1) -> dict:
    done = store.finished()
    others = cfg.variants[1:]
    level = cfg.level / len(others)  # for intervals; the p values are adjusted with Holm instead
    cells, measured = {}, {}
    for t in cfg.tasks:
        for v in cfg.variants:
            rs = [r for (tn, vn, _), r in sorted(done.items()) if (tn, vn) == (t.name, v.name)]
            cells[t.name, v.name] = (sum(r["status"] == "pass" for r in rs), len(rs))
            measured[t.name, v.name] = {k: [r[k] for r in rs if r[k] is not None] for k, _ in MEASURES}
    out = {
        "runs": len(done),
        "planned": len(cfg.tasks) * len(cfg.variants) * cfg.runs,
        "spent": store.cost(),
        "look": look,
        "looks": cfg.looks,
        "alpha": cfg.alpha,
        "level": cfg.level,
        "baseline": cfg.baseline.name,
        "tasks": [t.name for t in cfg.tasks],
        "variants": [],
        "comparisons": [],
        "cells": {t.name: {v.name: list(cells[t.name, v.name]) for v in cfg.variants} for t in cfg.tasks},
    }
    for v in cfg.variants:
        mine = [cells[t.name, v.name] for t in cfg.tasks]
        passes, runs = sum(c[0] for c in mine), sum(c[1] for c in mine)
        rates = [c[0] / c[1] for c in mine if c[1]]
        errors = sum(r["status"] == "error" and r["variant"] == v.name for r in store.records)
        late = sum(timed_out(r) for (_, vn, _), r in done.items() if vn == v.name)
        means = {}
        for k, _ in MEASURES:
            per_task = [fmean(x) for t in cfg.tasks if (x := measured[t.name, v.name][k])]
            means[k] = fmean(per_task) if per_task else None
        rate = fmean(rates) if rates else None
        out["variants"].append({"name": v.name, "passes": passes, "runs": runs, "rate": rate, "interval": stats.wilson((rate or 0) * runs, runs), "timeouts": late, "errors": errors, **means})
    base = cfg.baseline.name
    raw = [stats.exact_test([(cells[t.name, base], cells[t.name, v.name]) for t in cfg.tasks]) for v in others]
    for v, p, adjusted in zip(others, raw, stats.holm(raw), strict=True):
        used = [t.name for t in cfg.tasks if cells[t.name, base][1] and cells[t.name, v.name][1]]
        strata = [(cells[t, base], cells[t, v.name]) for t in used]
        d = stats.difference(strata)
        c = {"name": v.name, "tasks": len(used), "difference": d, "interval": stats.score_interval(strata, level), "level": level, "p": p, "adjusted_p": adjusted}
        gaps = [b[0] / b[1] - a[0] / a[1] for a, b in strata]
        c["new_tasks_interval"] = stats.cluster_bootstrap(gaps, level) if len(gaps) >= CLUSTER_MIN else None
        c["measures"] = {}
        for k, label in MEASURES:
            c["measures"][label] = stats.ratio_bootstrap([(measured[t, base][k], measured[t, v.name][k]) for t in used])
        c.update(_verdict(cfg, c, strata, look))
        out["comparisons"].append(c)
    return out


def _verdict(cfg: Config, c: dict, strata, look: int) -> dict:
    if look > cfg.looks:
        why = f"These results have been read at {look} sizes and {cfg.looks} were planned, so another verdict would not keep its error rate. Repeat the comparison in a new results folder."
        return {"verdict": "cannot tell", "why": why, "more_runs": None}
    if not strata:
        return {"verdict": "cannot tell yet", "why": "No task has finished runs for both variants.", "more_runs": None}
    shift = sum(b[0] - b[1] * (a[0] + b[0]) / (a[1] + b[1]) for a, b in strata)
    if c["adjusted_p"] <= cfg.level and c["difference"] * shift <= 0:
        why = "Some tasks have many more runs than others, and the test and the average over tasks point in different directions. Finish the missing runs."
        return {"verdict": "cannot tell yet", "why": why, "more_runs": None}
    if c["adjusted_p"] <= cfg.level:
        word = "better" if c["difference"] > 0 else "worse"
        return {"verdict": word, "why": f"A difference this large would be rare if the change did nothing (adjusted p = {_p(c['adjusted_p'])}, limit {cfg.level:g}).", "more_runs": None}
    have = min(sum(a[1] for a, _ in strata), sum(b[1] for _, b in strata))
    rate = sum(a[0] for a, _ in strata) / sum(a[1] for a, _ in strata)
    try:
        need = stats.runs_needed(rate, cfg.min_effect, c["level"])
    except ValueError as e:
        return {"verdict": "cannot tell yet", "why": f"{e} Choose a smaller min_effect.", "more_runs": None}
    per_task = math.ceil(need / len(strata))
    low, high = c["interval"]
    # Near 0% or 100% a change of this size fits in one direction only, and the number of runs is for that one.
    aside = f" With the baseline at {_pct(rate)} only a "
    if rate + cfg.min_effect > 1 + 1e-9:
        aside += "drop can be that large. To see a gain, use harder tasks."
    elif rate - cfg.min_effect < -1e-9:
        aside += "gain can be that large. To see a drop, use easier tasks."
    else:
        aside = ""
    if have >= need:
        return {
            "verdict": "cannot tell",
            "why": f"There were enough runs to find a change of {cfg.min_effect * 100:.0f} points in most cases, and none was found. The real change is probably between {_points(low)} and {_points(high)} points.{aside}",
            "more_runs": 0,
        }
    more = per_task * len(strata) - have
    why = f"About {more} more runs per variant are needed ({per_task} per task in all) to find a change of {cfg.min_effect * 100:.0f} points 8 times out of 10.{aside}"
    if look >= cfg.looks:
        why += " This was the last planned look, so make them in a new results folder."
    return {"verdict": "cannot tell yet", "why": why, "more_runs": more}


def _p(p: float) -> str:
    return "below 0.0001" if p < 0.0001 else f"{p:.4f}" if p < 0.01 else f"{p:.3f}" if p < 0.1 else f"{p:.2f}"


def _points(x: float) -> str:
    n = round(x * 100)
    return f"{n:+d}" if n else "0"


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _level(level: float) -> str:
    return f"{100 * (1 - level):.4g}%"


def _measures(v: dict) -> list[str]:
    return ["-" if v["cost"] is None else f"${v['cost']:.4f}", "-" if v["turns"] is None else f"{v['turns']:.1f}", "-" if v["seconds"] is None else f"{v['seconds']:.0f}s"]


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return ["  ".join(x.ljust(w) for x, w in zip(r, widths, strict=True)).rstrip() for r in rows]


def _variant_rows(a: dict) -> list[list[str]]:
    rows = [["variant", "passed", "pass rate", "95% interval", "cost", "turns", "time", "timeouts", "errors"]]
    for v in a["variants"]:
        rate = ["-", "-"] if v["rate"] is None else [_pct(v["rate"]), f"{_pct(v['interval'][0])} to {_pct(v['interval'][1])}"]
        rows.append([v["name"] + (" (baseline)" if v["name"] == a["baseline"] else ""), f"{v['passes']} of {v['runs']}", *rate, *_measures(v), str(v["timeouts"]), str(v["errors"])])
    return rows


def _task_rows(a: dict) -> list[list[str]]:
    names = [v["name"] for v in a["variants"]]
    return [["task", *names]] + [[t, *(f"{a['cells'][t][n][0]}/{a['cells'][t][n][1]}" for n in names)] for t in a["tasks"]]


def _facts(a: dict, c: dict) -> list[tuple[str, str]]:
    lv = _level(c["level"])
    where = "this task" if c["tasks"] == 1 else f"these {c['tasks']} tasks"
    out = [("pass rate", f"{_points(c['difference'])} points ({lv} interval {_points(c['interval'][0])} to {_points(c['interval'][1])}) on {where}")]
    p = f"p = {_p(c['p'])}" + (f", {_p(c['adjusted_p'])} after correction for {len(a['comparisons'])} comparisons" if len(a["comparisons"]) > 1 else "")
    out.append(("exact test", p.replace("= below", "below")))
    if c["new_tasks_interval"]:
        lo, hi = c["new_tasks_interval"]
        out.append(("tasks like these", f"{lv} interval {_points(lo)} to {_points(hi)} points (bootstrap over tasks)"))
    for label, m in c["measures"].items():
        if m:
            out.append((label, f"{m[0] * 100:+.0f}% (95% interval {m[1] * 100:+.0f}% to {m[2] * 100:+.0f}%)"))
    return out


def _notes(a: dict) -> list[str]:
    out = [f"Look {a['look']} of {a['looks']} planned. Each look may use an error rate of {a['level']:g}, {a['alpha']:g} in all."]
    if any(c["verdict"].startswith("cannot") and (c["interval"][0] > 0 or c["interval"][1] < 0) for c in a["comparisons"]):
        out.append("An interval that leaves out 0 next to 'cannot tell' is no contradiction: the interval is approximate, and the stricter exact test decides.")
    if a["runs"] < a["planned"]:
        out.append(f"Only {a['runs']} of {a['planned']} planned runs are finished.")
    if any(v["timeouts"] for v in a["variants"]):
        out.append("Timeouts count as failures. The cost and turns of a run that was cut off are unknown and left out, so the averages are too low for a variant with many.")
    if any(v["errors"] for v in a["variants"]):
        out.append("Runs in which the agent could not work are counted as errors, not as failures. If one variant has many more, look into that first.")
    out.append("The verdict is about pass rates on these tasks. Cost, turns and time are descriptions, without a test.")
    return out


def as_text(a: dict) -> str:
    lines = _table(_variant_rows(a)) + [""] + _table(_task_rows(a))
    for c in a["comparisons"]:
        lines += ["", f"{c['name']} against {a['baseline']}: {c['verdict'].upper()}", f"  {c['why']}"]
        facts = _facts(a, c)
        width = max(len(k) for k, _ in facts)
        lines += [f"  {k.ljust(width)}  {v}" for k, v in facts]
    return "\n".join(lines + [""] + _notes(a))


CSS = """:root{color-scheme:light dark;--bg:#fbfaf7;--fg:#22252a;--soft:#666c75;--line:#dcd9d1;--card:#fff;--good:#1d6b45;--bad:#a3341f;--open:#5b6472}
@media(prefers-color-scheme:dark){:root{--bg:#16181b;--fg:#e6e4df;--soft:#9aa0a8;--line:#33373d;--card:#1e2125;--good:#6fc79b;--bad:#ee8d78;--open:#aab2bd}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,sans-serif}main{max-width:860px;margin:auto;padding:28px 16px 60px}
h1{font-size:1.5rem;margin:0 0 20px}h2{font-size:1.1rem;margin:0 0 6px}section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px;margin:0 0 16px}
.better{color:var(--good)}.worse{color:var(--bad)}.open{color:var(--open)}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 12px 7px 0;border-bottom:1px solid var(--line);white-space:nowrap}th{font-weight:600;color:var(--soft);font-size:.86rem}
dl{display:grid;grid-template-columns:max-content 1fr;gap:3px 16px;margin:12px 0 0}dt{color:var(--soft)}dd{margin:0}svg{width:100%;height:auto;margin-top:12px;display:block}
p.note{color:var(--soft);font-size:.9rem;margin:6px 0}@media(max-width:520px){dl{grid-template-columns:1fr}dd{margin-bottom:6px}}"""


def _plot(c: dict) -> str:
    def x(v: float) -> float:
        return round(300 + v * 280, 1)

    lo, hi = c["interval"]
    label = f"Difference {_points(c['difference'])} points, interval {_points(lo)} to {_points(hi)}"
    return (
        f'<svg viewBox="0 0 600 54" role="img" aria-label="{label}"><g stroke="currentColor"><path d="M20 24H580" opacity=".2"/><path d="M300 8V36" opacity=".5"/>'
        f'<path d="M{x(lo)} 24H{x(hi)}" stroke-width="5" opacity=".6"/></g><circle cx="{x(c["difference"])}" cy="24" r="7" fill="currentColor"/>'
        '<g fill="currentColor" font-size="12" opacity=".7"><text x="20" y="50">-100</text><text x="300" y="50" text-anchor="middle">0 points</text><text x="580" y="50" text-anchor="end">+100</text></g></svg>'
    )


def as_html(a: dict) -> str:
    def table(rows):
        head, *body = [[escape(x) for x in r] for r in rows]
        return '<div class="scroll"><table><tr>' + "".join(f"<th>{x}</th>" for x in head) + "</tr>" + "".join("<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for r in body) + "</table></div>"

    parts = []
    for c in a["comparisons"]:
        kind = c["verdict"] if c["verdict"] in ("better", "worse") else "open"
        facts = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in _facts(a, c))
        title = f'{escape(c["name"])} against {escape(a["baseline"])}: <span class="{kind}">{escape(c["verdict"])}</span>'
        parts.append(f'<section><h2>{title}</h2>{escape(c["why"])}<div class="{kind}">{_plot(c)}</div><dl>{facts}</dl></section>')
    parts.append(f"<section><h2>Variants</h2>{table(_variant_rows(a))}</section><section><h2>Passed runs by task</h2>{table(_task_rows(a))}</section>")
    parts += [f'<p class="note">{escape(n)}</p>' for n in _notes(a)]
    head = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + TITLE
    return f'{head}<style>{CSS}</style></head><body><main><h1>Comparison of agent setups</h1>{"".join(parts)}</main></body></html>\n'
