import hashlib
import json
import random
import sys
from pathlib import Path

import pytest

from gyeonjugi import config, report, runner
from gyeonjugi.cli import main

# A stand-in for an agent. It reads the prompt from standard input and does what rule.txt says.
AGENT = """
import json, pathlib, sys, time
prompt = sys.stdin.read()
rule = pathlib.Path("rule.txt").read_text(encoding="utf-8").strip()
n = len(sys.argv)
if rule == "crash":
    sys.exit("not logged in")
if rule == "sleep":
    time.sleep(30)
if rule == "peek":
    assert not pathlib.Path("secret.txt").exists()
if rule != "lazy":
    pathlib.Path("answer.txt").write_text(prompt, encoding="utf-8")
cost = {"lazy": 0.01}.get(rule, 0.02)
if rule != "plain":
    print(json.dumps({"type": "result", "subtype": "success", "result": "done", "total_cost_usd": cost, "num_turns": 3, "is_error": False}))
"""
CHECK = "import pathlib, sys; sys.exit(0 if pathlib.Path('answer.txt').exists() and pathlib.Path('answer.txt').read_text(encoding='utf-8') == '견주기 go' else 1)"


def project(tmp_path: Path, rules=("lazy", "good"), top="", tasks=("one",)) -> Path:
    (tmp_path / "agent.py").write_text(AGENT, encoding="utf-8")
    (tmp_path / "copies").mkdir(exist_ok=True)
    (tmp_path / "hidden").mkdir(exist_ok=True)
    (tmp_path / "hidden" / "secret.txt").write_text("x", encoding="utf-8")
    text = f'agent = ["{{python}}", {json.dumps(str(tmp_path / "agent.py"))}]\nwork_dir = "copies"\n{top}\n'
    for i, rule in enumerate(rules):
        folder = tmp_path / f"v{i}"
        folder.mkdir(exist_ok=True)
        (folder / "rule.txt").write_text(rule, encoding="utf-8")
        text += f'[[variant]]\nname = "{rule}"\nfiles = "v{i}"\n'
    for t in tasks:
        text += f'[[task]]\nname = "{t}"\nprompt = "견주기 go"\ncheck_files = "hidden"\ncheck = ["{{python}}", "-c", {json.dumps(CHECK)}]\n'
    f = tmp_path / "gyeonjugi.toml"
    f.write_text(text, encoding="utf-8")
    return f


def store_with(tmp_path, cells: dict, top="", costs=(0.01, 0.01), rules=("lazy", "good")):
    """A results folder filled with invented runs. cells: task -> passes per variant, out of `runs`."""
    cfg = config.load(project(tmp_path, rules=rules, top=top, tasks=tuple(cells)))
    store = runner.Store(cfg)
    for task, passes in cells.items():
        for v, k, cost in zip(cfg.variants, passes, costs, strict=True):
            for rep in range(cfg.runs):
                store.add((task, v.name, rep), {"status": "pass" if rep < k else "fail", "reason": "", "seconds": 10.0, "cost": cost, "turns": 4})
    return cfg, store


def test_a_whole_comparison(tmp_path, capsys):
    f = project(tmp_path, top="runs = 6")
    assert main(["run", "-c", str(f)]) == 0
    out = capsys.readouterr().out
    # 0 of 6 against 6 of 6: 2 of 924 orders are this extreme
    assert "good against lazy: BETTER" in out
    assert "p = 0.0022" in out and round(2 / 924, 4) == 0.0022
    assert "lazy (baseline)  0 of 6" in out and "6 of 6" in out and "+100 points" in out
    assert "cost        +100%" in out
    assert "one   0/6" in out
    assert list((tmp_path / "copies").iterdir()) == []
    assert main(["run", "-c", str(f)]) == 0
    assert "runs to make" not in capsys.readouterr().out
    assert len((tmp_path / "gyeonjugi-results" / "runs.jsonl").read_text(encoding="utf-8").splitlines()) == 12


def test_the_agent_never_sees_the_check_files(tmp_path, capsys):
    f = project(tmp_path, rules=("lazy", "peek"), top="runs = 2")
    main(["run", "-c", str(f)])
    assert "peek             2 of 2" in capsys.readouterr().out


def test_cannot_tell_yet_and_the_number_of_runs(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (2, 3), "b": (3, 4)}, top="runs = 5\nmin_effect = 0.4\nlooks = 1")
    a = report.analyse(cfg, store)
    c = a["comparisons"][0]
    # baseline 5 of 10. From the hand-worked example 25 runs find 50% against 90%, so 13 per task, 26 in all, 16 more.
    assert c["verdict"] == "cannot tell yet" and c["more_runs"] == 16
    assert c["difference"] == pytest.approx(0.2)
    # both tasks by hand: passes in the variant 7, expected 6, so p is the chance of anything but exactly 6
    # a: 5 passes in 10 runs -> k with C(5,k)C(5,5-k)/252; b: 7 passes in 10 runs -> C(5,k)C(5,7-k)/120
    pa = [x / 252 for x in (1, 25, 100, 100, 25, 1)]
    pb = [0, 0, 10 / 120, 50 / 120, 50 / 120, 10 / 120]
    assert c["p"] == pytest.approx(1 - sum(pa[i] * pb[6 - i] for i in range(1, 5)))
    text = report.as_text(a)
    assert "good against lazy: CANNOT TELL YET" in text
    assert "About 16 more runs per variant are needed (13 per task in all) to find a change of 40 points" in text
    assert "a     2/5   3/5" in text


def test_a_baseline_near_the_end_can_only_change_one_way(tmp_path):
    cfg, store = store_with(tmp_path, {t: (5, 5) for t in "abcd"}, top="runs = 5")
    c = report.analyse(cfg, store)["comparisons"][0]
    # 100% against 80% at 0.025: (2.24140 * sqrt(2 * .9 * .1) + 0.84162 * sqrt(.16))^2 / .04 = 41.4, with the correction 50.96,
    # so 51 runs, 13 for each of 4 tasks, 52 - 20 = 32 more
    assert c["more_runs"] == 32 and "With the baseline at 100% only a drop can be that large. To see a gain, use harder tasks." in c["why"]
    for name, passes, text in (("low", 0, "at 0% only a gain"), ("middle", 3, "")):
        (tmp_path / name).mkdir()
        cfg, store = store_with(tmp_path / name, {"a": (passes, passes)}, top="runs = 5")
        why = report.analyse(cfg, store)["comparisons"][0]["why"]
        assert text in why and ("only a" in why) is bool(text)


def test_worse_and_enough_runs(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (10, 0)}, top="runs = 10")
    assert report.analyse(cfg, store)["comparisons"][0]["verdict"] == "worse"
    cfg, store = store_with(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, {"a": (20, 20)}, top="runs = 40\nmin_effect = 0.5")
    c = report.analyse(cfg, store)["comparisons"][0]
    assert c["verdict"] == "cannot tell" and c["more_runs"] == 0 and "none was found" in c["why"]


def test_two_comparisons_are_corrected(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (0, 4, 2)}, top="runs = 4\nlooks = 1", costs=(0.01, 0.01, 0.01), rules=("lazy", "good", "peek"))
    good, peek = report.analyse(cfg, store)["comparisons"]
    assert good["p"] == pytest.approx(2 / 70) and good["adjusted_p"] == pytest.approx(4 / 70)
    assert good["verdict"] == "cannot tell yet"  # 0.029 alone would have passed 0.05
    assert peek["p"] == pytest.approx(12 / 28)  # both passes on one side: 6 of the 28 ways, on either side
    assert good["level"] == pytest.approx(0.025)


def test_bootstrap_over_tasks_needs_ten_tasks(tmp_path):
    cfg, store = store_with(tmp_path, {f"t{i}": (1, 2) for i in range(10)}, top="runs = 3")
    a = report.analyse(cfg, store)
    assert a["comparisons"][0]["new_tasks_interval"] == pytest.approx((1 / 3, 1 / 3))
    assert "tasks like these" in report.as_text(a)
    (tmp_path / "nine").mkdir()
    cfg, store = store_with(tmp_path / "nine", {f"t{i}": (1, 2) for i in range(9)}, top="runs = 3")
    assert report.analyse(cfg, store)["comparisons"][0]["new_tasks_interval"] is None


def test_looks_are_counted(tmp_path, capsys):
    f = project(tmp_path, top="runs = 2\nlooks = 2")
    main(["run", "-c", str(f)])
    main(["report", "-c", str(f)])
    assert "Look 1 of 2" in capsys.readouterr().out
    main(["run", "-c", str(f), "--runs", "3"])
    out = capsys.readouterr().out
    assert "2 runs to make, 4 already there" in out and "Look 2 of 2" in out and "in a new results folder" in out
    main(["run", "-c", str(f), "--runs", "9"])
    out = capsys.readouterr().out
    assert "good against lazy: CANNOT TELL\n" in out and "read at 3 sizes and 2 were planned" in out
    f.write_text(f.read_text(encoding="utf-8").replace("looks = 2", "looks = 9"), encoding="utf-8")
    assert main(["report", "-c", str(f), "--runs", "9"]) == 1
    assert "They cannot change afterwards" in capsys.readouterr().err


def test_two_looks_keep_the_false_alarm_rate(tmp_path):
    from gyeonjugi import stats

    rng, alarms, n = random.Random(21), 0, 1200
    for _ in range(n):
        ps = [rng.uniform(0.2, 0.8) for _ in range(4)]
        cells = [[[0, 0], [0, 0]] for _ in ps]
        for _look in range(2):
            for cell, p in zip(cells, ps, strict=True):
                for side in cell:
                    side[0] += sum(rng.random() < p for _ in range(5))
                    side[1] += 5
            if stats.exact_test([(tuple(a), tuple(b)) for a, b in cells]) <= 0.025:
                alarms += 1
                break
    assert alarms / n < 0.06


def test_changed_setup_is_refused(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    main(["run", "-c", str(f)])
    (tmp_path / "v1" / "rule.txt").write_text("lazy", encoding="utf-8")
    assert main(["report", "-c", str(f)]) == 1
    assert "one with good" in capsys.readouterr().err


def test_errors_are_not_failures(tmp_path, capsys):
    f = project(tmp_path, rules=("crash", "crash2"), top="runs = 9\njobs = 1")
    (tmp_path / "v1" / "rule.txt").write_text("crash", encoding="utf-8")
    assert main(["run", "-c", str(f)]) == 3
    out = capsys.readouterr().out
    assert "5 runs in a row ended in an error" in out and "not logged in" in out
    assert runner.Store(config.load(f)).finished() == {}


@pytest.mark.parametrize("subtype,code,status", [("error_max_turns", 1, "fail"), ("success", 0, "error"), ("error_during_execution", 1, "error")])
def test_reaching_a_limit_is_a_failure_but_a_broken_agent_is_an_error(tmp_path, subtype, code, status):
    cfg = config.load(project(tmp_path))
    result = {"type": "result", "subtype": subtype, "is_error": True, "result": "x", "total_cost_usd": 0.5, "num_turns": 9}
    (tmp_path / "agent.py").write_text(f"import sys; print({json.dumps(json.dumps(result))}); sys.exit({code})", encoding="utf-8")
    r = runner.run_once(cfg, cfg.tasks[0], cfg.variants[0], runner.Processes())
    assert (r["status"], r["cost"], r["turns"]) == (status, 0.5, 9)


def test_timeout_is_a_failure(tmp_path):
    cfg = config.load(project(tmp_path, rules=("lazy", "sleep"), top='timeout = "1s"'))
    r = runner.run_once(cfg, cfg.tasks[0], cfg.variants[1], runner.Processes())
    assert r["status"] == "fail" and r["reason"] == "no answer within 1 seconds" and r["seconds"] < 8


def test_a_run_that_leaves_something_running_is_not_a_timeout(tmp_path):
    cfg = config.load(project(tmp_path, top='timeout = "6s"'))
    leave = "import pathlib, subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(9)'])\npathlib.Path('answer.txt').write_text(sys.stdin.read(), encoding='utf-8')\n"
    (tmp_path / "agent.py").write_text("import sys; sys.stdin.reconfigure(encoding='utf-8')\n" + leave, encoding="utf-8")
    r = runner.run_once(cfg, cfg.tasks[0], cfg.variants[0], runner.Processes())
    assert (r["status"], r["reason"]) == ("pass", "") and r["seconds"] < 6


def test_check_files_are_never_written_through_a_link(tmp_path):
    cfg = config.load(project(tmp_path))
    mine = tmp_path / "mine.txt"
    mine.write_text("precious", encoding="utf-8")
    try:
        (tmp_path / "try").symlink_to(mine)
    except OSError:
        pytest.skip("links are not allowed here")
    (tmp_path / "agent.py").write_text(f"import os; os.symlink({str(mine)!r}, 'secret.txt')", encoding="utf-8")
    runner.run_once(cfg, cfg.tasks[0], cfg.variants[0], runner.Processes())
    assert mine.read_text(encoding="utf-8") == "precious"


def test_copies_are_fresh_and_replace_what_is_in_the_way(tmp_path):
    source, folder = tmp_path / "source", tmp_path / "folder"
    (source / "sub").mkdir(parents=True)
    (source / "a.txt").write_text("new", encoding="utf-8")
    (source / "sub" / "b.txt").write_text("new", encoding="utf-8")
    (folder / "a.txt").mkdir(parents=True)  # a folder where a file belongs, and the other way round
    (folder / "sub").write_text("old", encoding="utf-8")
    (folder / "kept.txt").write_text("kept", encoding="utf-8")
    runner.lay_over(source, folder)
    assert {f.relative_to(folder).as_posix(): f.read_text(encoding="utf-8") for f in folder.rglob("*") if f.is_file()} == {"a.txt": "new", "sub/b.txt": "new", "kept.txt": "kept"}
    (folder / "a.txt").write_text("changed by an agent", encoding="utf-8")
    assert (source / "a.txt").read_text(encoding="utf-8") == "new"


def link(new: Path, target: str) -> None:
    try:
        new.symlink_to(target, target_is_directory=(new.parent / target).is_dir())
    except OSError:
        pytest.skip("links are not allowed here")


def test_relative_links_reach_the_copy(tmp_path):
    # 0.1.0 dropped them in silence, so a linked skill or CLAUDE.md was never tested
    shared, source, folder = tmp_path / "shared", tmp_path / "v", tmp_path / "copy"
    for d in (shared, source / ".claude" / "skills", folder):
        d.mkdir(parents=True)
    (shared / "SKILL.md").write_text("linked", encoding="utf-8")
    link(source / "CLAUDE.md", "../shared/SKILL.md")
    link(source / ".claude" / "skills" / "mine", "../../../shared")
    link(source / "gone.md", "../nowhere.md")
    runner.lay_over(source, folder)
    assert (folder / "CLAUDE.md").read_text(encoding="utf-8") == "linked"
    assert (folder / ".claude/skills/mine/SKILL.md").read_text(encoding="utf-8") == "linked"
    assert not (folder / "CLAUDE.md").is_symlink() and not (folder / "gone.md").exists()


def test_a_change_behind_a_link_is_noticed(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "SKILL.md").write_text("one", encoding="utf-8")
    link(tmp_path / "v1" / "skill", "../shared")
    assert main(["run", "-c", str(f)]) == 0
    (tmp_path / "shared" / "SKILL.md").write_text("two", encoding="utf-8")
    assert main(["report", "-c", str(f)]) == 1
    assert "(one with good)" in capsys.readouterr().err


def test_a_link_to_a_folder_that_holds_it_is_refused(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    link(tmp_path / "v1" / "me", ".")
    assert main(["run", "-c", str(f)]) == 1
    assert "is a link to a folder that holds it" in capsys.readouterr().err


def test_fingerprint_of_plain_folders_is_that_of_0_1_0(tmp_path):
    folder = tmp_path / "v"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "b.txt").write_bytes(b"two")
    (folder / "a.txt").write_bytes(b"one")
    task, variant = config.Task("t", "go", ["x"]), config.Variant("v", folder)
    cfg = config.Config(tmp_path / "f", [task], [variant], ["agent"], tmp_path / "r")
    before = cfg.fingerprint(task, variant)
    text = repr((["agent"], 300.0, "go", ["x"], [])).encode() + b"\0folder\0folder\0folder\0a.txt\x003\0one\0sub/b.txt\x003\0two"
    assert before == hashlib.sha256(text).hexdigest()[:16]
    (folder / ".DS_Store").write_bytes(b"x")  # opening the folder in Finder is not a change
    (folder / "sub" / "__pycache__").mkdir()
    (folder / "sub" / "__pycache__" / "b.pyc").write_bytes(b"x")
    assert cfg.fingerprint(task, variant) == before


def test_a_mistake_can_be_corrected_after_nothing_but_errors(tmp_path, capsys):
    f = project(tmp_path, rules=("crash", "good"), top="runs = 1")
    good = f.read_text(encoding="utf-8")
    f.write_text(good.replace("agent.py", "agnet.py"), encoding="utf-8")
    assert main(["run", "-c", str(f)]) == 1
    assert "Every run so far ended in an error" in capsys.readouterr().err
    f.write_text(good, encoding="utf-8")
    (tmp_path / "v0" / "rule.txt").write_text("lazy", encoding="utf-8")
    assert main(["run", "-c", str(f)]) == 0
    out = capsys.readouterr().out
    assert "good against crash: CANNOT TELL YET" in out and "on this task" in out
    row = next(x for x in out.splitlines() if x.startswith("good "))
    assert "1 of 1" in row and row.split()[-1] == "1"  # the error is still counted


def test_a_page_replaces_only_a_page(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    assert main(["run", "-c", str(f)]) == 0
    mine, page = tmp_path / "notes.md", tmp_path / "page.html"
    mine.write_text("mine", encoding="utf-8")
    assert main(["report", "-c", str(f), "--html", str(mine)]) == 1
    assert "exists and is not a gyeonjugi page" in capsys.readouterr().err and mine.read_text(encoding="utf-8") == "mine"
    assert main(["report", "-c", str(f), "--html", str(tmp_path / "no" / "p.html")]) == 1
    assert "There is no folder" in capsys.readouterr().err
    for _ in range(2):
        assert main(["report", "-c", str(f), "--html", str(page)]) == 0
    assert report.TITLE in page.read_text(encoding="utf-8")


def test_timeouts_are_shown_apart_from_other_failures(tmp_path, capsys):
    f = project(tmp_path, rules=("good", "sleep"), top='runs = 2\ntimeout = "2s"')
    assert main(["run", "-c", str(f), "--runs", "1"]) == 0
    out = capsys.readouterr().out
    header, good, sleep = out[out.index("variant ") :].splitlines()[:3]
    assert header.split()[-2:] == ["timeouts", "errors"]
    assert good.split()[-2:] == ["0", "0"] and sleep.split()[-2:] == ["1", "0"] and "0 of 1" in sleep
    assert "Timeouts count as failures" in out


def test_a_timeout_counts_toward_the_cost_limit(tmp_path, capsys):
    f = project(tmp_path, rules=("good", "sleep"), top='runs = 50\njobs = 1\nmax_cost_usd = 0.1\ntimeout = "2s"')
    cfg = config.load(f)
    store = runner.Store(cfg)
    store.add(("one", "good", 0), {"status": "pass", "reason": "", "seconds": 1, "cost": 0.02, "turns": 1})
    for rep in range(4):
        store.add(("one", "sleep", rep), {"status": "fail", "reason": "no answer within 2 seconds", "seconds": 2, "cost": None, "turns": None})
    # 0.02 reported and four cut off, taken as 0.02 each, make 0.10
    assert main(["run", "-c", str(f)]) == 3
    assert "another run could pass the cost limit of $0.1 (spent $0.1000)" in capsys.readouterr().out


def test_two_runs_at_once_are_refused(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    with runner.only_one(tmp_path / "gyeonjugi-results"):
        assert main(["run", "-c", str(f)]) == 1
    assert "Another gyeonjugi run is using gyeonjugi-results" in capsys.readouterr().err
    assert main(["run", "-c", str(f)]) == 0


def test_odd_text_from_an_agent_does_not_lose_a_run(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (0, 0)}, top="runs = 1")
    # a line separator, half of a character pair, and Korean
    store.add(("a", "lazy", 0), {"status": "fail", "reason": "x\u2028y\ud800 견주기", "seconds": 1, "cost": None, "turns": None})
    assert [r["reason"] for r in runner.Store(cfg).records] == ["", "", "x\u2028y\ud800 견주기"]
    with store.file.open("ab") as f:
        f.write("견".encode()[:1])  # cut inside a letter by a crash
    assert len(runner.Store(cfg).records) == 3


def test_a_damaged_list_of_looks_is_explained(tmp_path, capsys):
    f = project(tmp_path, top="runs = 1")
    main(["run", "-c", str(f)])
    (tmp_path / "gyeonjugi-results" / "looks.json").write_text("", encoding="utf-8")
    assert main(["report", "-c", str(f)]) == 1
    assert "looks.json in the results folder is damaged" in capsys.readouterr().err


def test_no_direction_when_test_and_average_disagree(tmp_path):
    cfg = config.load(project(tmp_path, tasks=("a", "b"), top="looks = 1"))
    # a: 30 of 100 against 55 of 100, b: 3 of 3 against 1 of 3. The average is (25 - 66.7) / 2 = -20.8 points,
    # but the test sees 12.5 - 1 = 11.5 more passes than expected.
    strata = [((30, 100), (55, 100)), ((3, 3), (1, 3))]
    c = {"adjusted_p": 0.002, "difference": -0.208, "level": 0.05, "interval": (-0.5, 0.1)}
    v = report._verdict(cfg, c, strata, 1)
    assert v["verdict"] == "cannot tell yet" and "different directions" in v["why"]


def test_cost_limit(tmp_path, capsys):
    f = project(tmp_path, rules=("good", "peek"), top="runs = 50\njobs = 1\nmax_cost_usd = 0.1")
    assert main(["run", "-c", str(f)]) == 3
    assert "another run could pass the cost limit of $0.1 (spent $0.1000)" in capsys.readouterr().out
    assert runner.Store(config.load(f)).cost() == pytest.approx(0.1)
    assert main(["report", "-c", str(f)]) == 3
    assert "95 are missing" in capsys.readouterr().out and not (tmp_path / "gyeonjugi-results" / "looks.json").exists()
    assert main(["report", "-c", str(f), "--early"]) == 0
    assert "Only 5 of 100 planned runs are finished" in capsys.readouterr().out


def test_cost_limit_needs_an_agent_that_reports_cost(tmp_path, capsys):
    f = project(tmp_path, rules=("plain", "good"), top="runs = 50\njobs = 1\nmax_cost_usd = 5")
    assert main(["run", "-c", str(f)]) == 3
    assert "does not report its cost" in capsys.readouterr().out


def test_order_is_balanced_and_repeatable(tmp_path):
    cfg = config.load(project(tmp_path, top="runs = 4", tasks=("a", "b", "c")))
    keys = runner.order(cfg)
    assert keys == runner.order(cfg) and len(set(keys)) == 24
    for i in range(0, 24, 6):
        assert {k[:2] for k in keys[i : i + 6]} == {(t, v) for t in "abc" for v in ("lazy", "good")}
    assert [k[:2] for k in keys[:6]] != [k[:2] for k in keys[6:12]]


def test_a_cut_line_in_the_results_is_run_again(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (1, 1)}, top="runs = 2")
    data = store.file.read_text(encoding="utf-8")
    store.file.write_text(data[:-20], encoding="utf-8")
    again = runner.Store(cfg)
    assert len(again.finished()) == 3
    missing = [k for k in runner.order(cfg) if k not in again.finished()]
    again.add(missing[0], {"status": "pass", "reason": "", "seconds": 1, "cost": None, "turns": None})
    assert len(runner.Store(cfg).finished()) == 4


def test_command_template():
    assert runner.fill(["x", "-p", "{prompt}", "{args}", "end"], "hi", ["--m", "1"]) == (["x", "-p", "hi", "--m", "1", "end"], "")
    assert runner.fill(["x"], "hi", ["--m"]) == (["x", "--m"], "hi")


def test_check_reports_a_task_that_already_passes(tmp_path, capsys):
    f = project(tmp_path)
    assert main(["check", "-c", str(f)]) == 0
    text = f.read_text(encoding="utf-8")
    f.write_text(text[: text.index("[[task]]")] + '[[task]]\nname = "easy"\nprompt = "x"\ncheck = ["{python}", "-c", "pass"]\n', encoding="utf-8")
    assert main(["check", "-c", str(f)]) == 1
    assert "already passes" in capsys.readouterr().out


def test_canary(tmp_path, capsys):
    f = project(tmp_path)
    (tmp_path / "v0" / "CLAUDE.md").write_text("rules", encoding="utf-8")
    assert main(["check", "--canary", "-c", str(f)]) == 1
    assert "CLAUDE.md did not reach the agent" in capsys.readouterr().out
    (tmp_path / "v1" / "CLAUDE.md").write_text("rules", encoding="utf-8")
    (tmp_path / "v1" / "AGENTS.md").write_text("rules", encoding="utf-8")
    echo = "import json, pathlib; print(json.dumps({'type': 'result', 'num_turns': 1, 'result': pathlib.Path('CLAUDE.md').read_text(encoding='utf-8') if pathlib.Path('CLAUDE.md').exists() else ''}))"
    (tmp_path / "agent.py").write_text(echo, encoding="utf-8")
    assert main(["check", "--canary", "-c", str(f)]) == 0
    out = capsys.readouterr().out
    # with one word for all files it cannot be known which of two was read
    assert "ok, CLAUDE.md reached the agent" in out and "ok, at least one of CLAUDE.md and AGENTS.md reached the agent" in out
    assert (tmp_path / "v0" / "CLAUDE.md").read_text(encoding="utf-8") == "rules"


def test_plan(tmp_path, capsys):
    f = project(tmp_path, top="runs = 5\nlooks = 1\nmin_effect = 0.4")
    assert main(["plan", "-c", str(f), "--cost", "0.1"]) == 0
    out = capsys.readouterr().out
    assert "40 points       25             50           $5.00" in out
    # with 5 against 5 only 0/5 vs 4/5 or more extreme tables pass 0.05, so the chance is small
    assert "The file now asks for 5 runs per task, 10 in all. The chance of finding a change of 40 points is about" in out


def test_page_is_escaped_and_self_contained(tmp_path):
    cfg, store = store_with(tmp_path, {"a": (0, 5)}, top="runs = 5")
    a = report.analyse(cfg, store)
    a["variants"][0]["name"] = a["baseline"] = "<script>x"
    a["cells"] = {t: {"<script>x": v["lazy"], "good": v["good"]} for t, v in a["cells"].items()}
    page = report.as_html(a)
    assert "<script" not in page and "&lt;script&gt;x" in page
    assert "http" not in page and "src=" not in page
    assert '<span class="better">better</span>' in page and "+100 points" in page


@pytest.mark.parametrize(
    "change,message",
    [
        (("runs = 2", "runs = 0"), "runs must be a whole number from 1 to 1000"),
        (("runs = 2", "run = 2"), "unknown setting: run"),
        (("runs = 2", 'timeout = "soon"'), "timeout must be a time"),
        (("runs = 2", 'baseline = "x"'), "The baseline 'x' is not one of the variants"),
        (("runs = 2", 'results = "v0/out"'), "lies inside v0"),
        (('work_dir = "copies"', 'work_dir = "v0"'), "work_dir lies inside v0"),
        (("runs = 2", 'results = "."'), "results must name a folder of its own"),
        (('name = "good"', 'name = "LAZY"'), "Two variants are called LAZY"),
        (('name = "good"', 'name = "a/b"'), "Each variant needs a name"),
        (('files = "v1"', 'files = "nope"'), "there is no folder nope"),
        (("check = ", "chek = "), "unknown setting: chek"),
        (("runs = 2", "runs = = 2"), "cannot be read"),
    ],
)
def test_mistakes_in_the_file(tmp_path, capsys, change, message):
    f = project(tmp_path, top="runs = 2")
    text = f.read_text(encoding="utf-8")
    assert change[0] in text
    f.write_text(text.replace(*change, 1), encoding="utf-8")
    assert main(["run", "-c", str(f)]) == 1
    assert message in capsys.readouterr().err


def test_init_writes_a_working_example(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0 and main(["check"]) == 0
    assert "the check fails on the starting folder" in capsys.readouterr().out
    (tmp_path / "tasks/slug/start/slug.py").write_text("import re\n\n\ndef slug(t):\n    return '-'.join(re.findall(r'\\w+', t.lower()))\n", encoding="utf-8")
    assert main(["check"]) == 1  # a correct answer passes the check
    assert main(["init"]) == 1


PARSE = "import re\ndef parse_duration(t):\n    return sum(int(n) * {'h': 3600, 'm': 60, 's': 1}[u] for n, u in re.findall(r'(\\d+)([hms])', t))"


@pytest.mark.parametrize(
    "task,file,code,passes",
    [
        ("shorten", "shorten.py", "def shorten(t, n):\n    if len(t) <= n: return t\n    if n < 6: raise ValueError\n    return (t[:n - 2].rpartition(' ')[0] or t[:n - 3]).rstrip() + '...'", True),
        ("shorten", "shorten.py", "def shorten(t, n):\n    return t if len(t) <= n else t[:n].rpartition(' ')[0] + '...'", False),
        ("duration", "duration.py", PARSE.replace("    return", "    if not re.fullmatch(r'\\s*(\\d+[hms]\\s*)+', t): raise ValueError\n    return"), True),
        ("duration", "duration.py", PARSE, False),
    ],
)
def test_example_checks_ask_only_what_the_prompt_says(tmp_path, task, file, code, passes):
    # the first trial failed good answers, because a check wanted something the prompt did not mention
    check = Path(__file__).parents[1] / "examples" / "instructions" / "checks" / task / "check.py"
    (tmp_path / "check.py").write_bytes(check.read_bytes())
    (tmp_path / file).write_text(code, encoding="utf-8")
    got, _, err = runner.Processes().run(["{python}", "check.py"], tmp_path, 30)
    assert (got == 0) is passes, err


def test_example_comparison_loads(capsys):
    f = Path(__file__).parents[1] / "examples" / "instructions" / "gyeonjugi.toml"
    assert main(["check", "-c", str(f)]) == 0
    assert sys.version_info >= (3, 11)
