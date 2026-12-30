from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__, report, runner, stats
from .config import FILE, ConfigError, load

SAMPLE = '''# Two versions of an instruction file on one small task. Edit, then run: gyeonjugi check
runs = 5              # runs per task and variant
jobs = 2              # at the same time
timeout = "3m"        # for one run
max_cost_usd = 1.0    # stop before the total passes this
min_effect = 0.2      # the smallest change in pass rate you care about, here 20 points
looks = 2             # how often you plan to read a verdict while adding runs

[[variant]]           # the first variant is the baseline
name = "none"
args = ["--model", "haiku"]

[[variant]]
name = "with-rules"
files = "variants/with-rules"    # copied over the starting folder
args = ["--model", "haiku"]

[[task]]
name = "slug"
start = "tasks/slug/start"             # copied fresh for every run
check_files = "tasks/slug/check"       # copied in after the agent is done, so it cannot see or edit them
check = ["{python}", "check_slug.py"]  # exit code 0 means pass
prompt = "Write slug.py with a function slug(title) that turns a title into a URL slug."
'''
FILES = {
    FILE: SAMPLE,
    "variants/with-rules/CLAUDE.md": "Project rule: slugs keep Korean letters, are lower case, and never start or end with a hyphen.\n",
    "tasks/slug/start/README.md": "A small library for URL slugs.\n",
    "tasks/slug/check/check_slug.py": 'from slug import slug\n\nassert slug("Hello, World!") == "hello-world"\nassert slug("  \\uacac\\uc8fc\\uae30 Notes ") == "\\uacac\\uc8fc\\uae30-notes"\n',
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gyeonjugi", description="Find out whether a change to an agent's setup helps, with enough runs to know.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text):
        p = sub.add_parser(name, help=text, description=text)
        if name != "init":
            p.add_argument("-c", "--config", default=FILE, metavar="FILE", help=f"the comparison to use (default {FILE})")
        return p

    cmd("init", "write a small example comparison into this folder")
    p = cmd("plan", "show how many runs are needed to find a change, before spending anything")
    p.add_argument("--rate", type=float, default=0.5, help="the pass rate you expect from the baseline, 0 to 1 (default 0.5, the most demanding)")
    p.add_argument("--cost", type=float, metavar="USD", help="cost of one run, if no runs were made yet")
    p = cmd("check", "test the check commands on the starting folders")
    p.add_argument("--canary", action="store_true", help="also ask the agent once per variant whether its CLAUDE.md or AGENTS.md arrived (costs one short run each)")
    p = cmd("run", "make the missing runs, then report")
    p.add_argument("--runs", type=int, help="runs per task and variant, instead of the number in the file")
    p = cmd("report", "show the verdict")
    p.add_argument("--early", action="store_true", help="read a verdict before all planned runs are finished (uses up one look)")
    p.add_argument("--runs", type=int, help="runs per task and variant, if you gave run a different number")
    p.add_argument("--html", type=Path, metavar="FILE", help="also write a page")
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return init() if a.cmd == "init" else COMMANDS[a.cmd](a, _load(a))
    except (ConfigError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _load(a):
    cfg = load(a.config)
    if getattr(a, "runs", None) is not None:
        if not 1 <= a.runs <= 1000:
            raise ConfigError("--runs must be from 1 to 1000.")
        cfg = replace(cfg, runs=a.runs)
    return cfg


def init() -> int:
    if there := [f for f in FILES if Path(f).exists()]:
        raise ConfigError(f"{there[0]} already exists here. Nothing was written.")
    for name, text in FILES.items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(text, encoding="utf-8")
    print(f"Wrote {FILE} with one example task and two variants. Next: gyeonjugi check --canary, gyeonjugi plan, gyeonjugi run")
    return 0


def plan(a, cfg) -> int:
    if not 0 <= a.rate <= 1:
        raise ConfigError("--rate must be from 0 to 1.")
    store = runner.Store(cfg)
    costs = [r["cost"] for r in store.records if r["cost"] is not None]
    cost = a.cost if a.cost is not None else sum(costs) / len(costs) if costs else None
    pairs, tasks = len(cfg.variants) - 1, len(cfg.tasks)
    level = cfg.level / pairs
    print(f"{tasks} task{'s' * (tasks > 1)}, {len(cfg.variants)} variants, {cfg.looks} planned looks, baseline pass rate {a.rate:.0%}.")
    print(f"Error rate {cfg.alpha:g} in all, {level:.4g} for each comparison at each look.\n")
    rows = [["change to find", "runs per task", "runs in all", "cost"]]
    for effect in sorted({0.1, 0.2, 0.3, 0.4, 0.5, cfg.min_effect}):
        try:
            n = -(-stats.runs_needed(a.rate, effect, level) // tasks)
        except ValueError:
            continue
        total = n * tasks * len(cfg.variants)
        rows.append([f"{effect * 100:.0f} points", str(n), str(total), "-" if cost is None else f"${cost * total:.2f}"])
    print("\n".join(report._table(rows)))
    print("\nThese give an 80% chance of finding the change. Tasks that always pass or always fail tell you little.")
    total = cfg.runs * tasks * len(cfg.variants)
    line = f"The file now asks for {cfg.runs} runs per task, {total} in all."
    # The chance is worked out for the less favourable direction, like the table.
    chances = [stats.simulated_power(tasks, cfg.runs, a.rate, o, level) for o in (a.rate + cfg.min_effect, a.rate - cfg.min_effect) if 0 <= o <= 1] if tasks * cfg.runs <= 200 else []
    if chances:
        line += f" The chance of finding a change of {cfg.min_effect * 100:.0f} points is about {min(chances):.0%}."
    print(line)
    return 0


def check(a, cfg) -> int:
    found = runner.check_start(cfg)
    if a.canary:
        found += runner.canary(cfg)
    print("\n".join(report._table([list(x) for x in found])))
    return 1 if any("PROBLEM" in text for _, text in found) else 0


def run(a, cfg) -> int:
    why = runner.run_all(cfg, say=lambda s: print(s, flush=True))
    if why:
        print(f"Stopped early: {why}. The finished runs are kept. Run the same command again to go on, or read them now with: gyeonjugi report --early")
        return 3
    a.early, a.html, a.json = False, None, False
    return show(a, cfg)


def show(a, cfg) -> int:
    store = runner.Store(cfg)
    if store.records and not store.finished():
        raise ConfigError(f"Every run so far ended in an error, the last one: {store.records[-1]['reason']}. Correct that, then start gyeonjugi run again.")
    if not store.finished():
        raise ConfigError("There are no finished runs yet. Start with: gyeonjugi run")
    planned = {k for k in runner.order(cfg)}
    done = store.finished()
    missing = len(planned - set(done))
    if missing and not a.early:
        print(f"{len(done)} runs are finished, {missing} are missing, ${store.cost():.4f} spent. Go on with gyeonjugi run, or read them now with --early, which uses up one of {cfg.looks} looks.")
        return 3
    if a.html and a.html.exists() and report.TITLE not in a.html.read_text(encoding="utf-8", errors="replace")[:1000]:
        raise ConfigError(f"{a.html} exists and is not a gyeonjugi page. Choose another name.")
    if a.html and not a.html.parent.is_dir():
        raise ConfigError(f"There is no folder {a.html.parent} for the page.")
    result = report.analyse(cfg, store, report.take_look(cfg, len(done)))
    print(json.dumps(result, indent=2, ensure_ascii=False) if a.json else report.as_text(result))
    if a.html:
        a.html.write_text(report.as_html(result), encoding="utf-8")
        print(f"Wrote {a.html}", file=sys.stderr)
    return 0


COMMANDS = {"plan": plan, "check": check, "run": run, "report": show}
