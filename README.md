# gyeonjugi

Find out whether a change to an agent's setup really helps, or whether you saw one lucky run.

You add a line to CLAUDE.md, switch a model or install a skill, try it once, and it looks better. The next run could have gone the other way. A study of 60,000 agent runs found that scores from a single run per task moved by 2.2 to 6.0 percentage points depending on which run was picked, and it recommends several runs per task and a power analysis ([arXiv 2602.07150](https://arxiv.org/abs/2602.07150)). Studies of instruction files also disagree. One found lower median runtime and fewer output tokens with an AGENTS.md ([arXiv 2601.20404](https://arxiv.org/abs/2601.20404)). Another found that context files do not generally raise success rates and add over 20% to cost ([arXiv 2602.11988](https://arxiv.org/abs/2602.11988)). So it is worth testing yours, on your tasks.

gyeonjugi (견주기, Korean for comparing side by side) runs each task several times with each setup and gives a plain verdict: better, worse, or cannot tell yet.

```text
variant           passed    pass rate  95% interval  cost     turns  time  timeouts  errors
plain (baseline)  20 of 20  100%       84% to 100%   $0.0022  2.5    11s   0         0
edge-cases        20 of 20  100%       84% to 100%   $0.0038  2.7    20s   0         0

task      plain  edge-cases
duration  5/5    5/5
roman     5/5    5/5
csv       5/5    5/5
shorten   5/5    5/5

edge-cases against plain: CANNOT TELL YET
  About 32 more runs per variant are needed (13 per task in all) to find a change of 20 points 8 times out of 10. With the baseline at 100% only a drop can be that large. To see a gain, use harder tasks.
  pass rate   0 points (97.5% interval -22 to +22) on these 4 tasks
  exact test  p = 1.00
  cost        +72% (95% interval +58% to +88%)
  turns       +10% (95% interval -15% to +44%)
  time        +94% (95% interval +75% to +117%)
```

[한국어 안내](https://github.com/hyeonjoong/gyeonjugi/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/gyeonjugi/blob/main/docs/planning.ko.md)

## Start

```bash
pip install git+https://github.com/hyeonjoong/gyeonjugi
```

In an empty folder:

```bash
gyeonjugi init
```

This writes a small working comparison. Edit `gyeonjugi.toml`:

```toml
runs = 5              # runs per task and variant
max_cost_usd = 1.0    # stop before the total passes this
min_effect = 0.2      # the smallest change in pass rate you care about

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
check_files = "tasks/slug/check"       # copied in after the agent is done
check = ["{python}", "check_slug.py"]  # exit code 0 means pass
prompt = "Write slug.py with a function slug(title) that turns a title into a URL slug."
```

Then, in this order:

```bash
gyeonjugi check --canary
```

```bash
gyeonjugi plan
```

```bash
gyeonjugi run
```

- `check` makes sure each task fails before the agent has worked on it. With `--canary` it also hides a code word in each variant's CLAUDE.md or AGENTS.md and asks the agent for it. If the file never reaches the agent, both variants are the same and the comparison would find nothing.
- `plan` shows how many runs it takes to find a change of 10, 20 or 30 points, and what that costs. It is often more than people expect.
- `run` makes the missing runs and prints the report. Stop it whenever you like and start it again.
- `report --html page.html` writes a page. It replaces an earlier page of its own, but no other file. `--json` prints the numbers.

## Other agents and other changes

A variant is a folder of files to lay over the start, extra arguments, or both. That covers an instruction file, a skill, a model or an MCP configuration. The default agent is `claude -p` with your personal settings left out, file edits allowed and shell commands not allowed. Any command that works without a person can take its place:

```toml
agent = ["my-agent", "--quiet", "{args}", "{prompt}"]
```

Without `{prompt}` the prompt goes in on standard input. Without `{args}` the variant's arguments go at the end. The command starts inside the copy, so give a script of your own with its full path. Cost and turns are read from the JSON result that `claude -p` prints. For other agents only time and pass rates are reported, and `max_cost_usd` cannot be used.

## How it decides

- Runs go in rounds. Each round has every task with every variant once, in random order, so a slow hour or an early stop hits all variants alike.
- The verdict comes from an exact stratified test. It asks how often shuffling the variant labels within each task would give a difference this large.
- The interval for the difference is a stratified score interval, which stays honest when every run of a task passes. From 10 tasks on there is also a bootstrap over tasks, for the question of whether the result would hold on other tasks like these.
- With several variants, p values are corrected with Holm's method.
- Reading a result, adding runs and reading again raises the chance of a false alarm. The error rate is therefore split over the planned number of looks (`looks`, 2 by default). After that no verdict is given, and a new results folder is needed.
- If a file, prompt or argument changes after runs were made, old and new runs are not mixed. The tool stops and says what changed. Links in your folders are copied as the files they lead to, and a change there counts too.
- A run in which the agent could not work, such as a failed login, is an error, not a failure, and is made again by the next `gyeonjugi run`. A timeout counts as a failed task, and the report shows how many there were.

## What was tested

- 71 automated tests with hand-worked numbers. The exact test gives the published p = 0.040 for the penicillin example in the R manual.
- Simulation (`python tests/simulate.py`), with a nominal false alarm rate of 5%: 0.8% with one task and 10 runs, 2.7% to 3.5% with 4 to 20 tasks, 2.9% with two looks, 2.4% with three variants. The test is stricter than its label, as exact tests are. The price is somewhat more runs.
- In the same simulation the 95% score interval held the true difference 95% to 96% of the time. The bootstrap over tasks held it 91% of the time with 10 tasks and 94% with 20, and the interval for cost 92% to 94%, so these two are slightly too narrow. Planned experiments found the change 81% to 84% of the time, for a target of 80%.
- One real comparison, shown above: 40 runs of Claude Haiku on four small Python tasks, 12 cents in all, no timeouts or errors. One instruction file said to write simple code. The other added that unusual inputs should get "a sensible answer or a ValueError".

Every run of both variants passed, so the comparison says nothing about a gain in pass rate: the tasks were too easy for that. It leaves room for a real difference of up to about 22 points either way. What it does show is the price. With the longer rule the agent cost 72% more and took 94% longer on these tasks.

This was the second attempt. The first trial had an unfair check: on the `shorten` task it demanded a short text for limits of one to three characters, which the prompt never mentioned, and all five runs of the longer rule failed there because they raised a ValueError (15 of 20 against 18 of 20). That check was corrected, and two more demands that the prompts did not make were removed before the comparison was repeated in full. The files are in [examples/instructions](https://github.com/hyeonjoong/gyeonjugi/tree/main/examples/instructions). Read the logs in the results folder before you believe a verdict.

## Limits

- The verdict is about your tasks. Four tasks say little about a fifth.
- Agents work in a temporary copy, which is not a sandbox. The check runs code the agent wrote, on your machine. Use a container for anything you would not run yourself.
- The canary was tried with a real agent: it reported a CLAUDE.md that Claude Code had skipped because of where the copies were, and a file that did arrive. A full comparison in which Claude Code finds CLAUDE.md in the copy by itself has not been made yet. The comparison above passed the file as an argument.
- The cost limit works with what the agent reports. A run that is cut off by the timeout reports nothing and is taken to have cost as much as the most expensive run so far. A run that costs more than any before it can still go over the limit.
- The number of further runs is an estimate from the baseline's pass rate so far. It changes when that rate does.
- Prompt caching makes later runs cheaper than the first. Random order spreads this over the variants but does not remove it.
- Tasks that always pass or always fail tell you nothing about pass rates.
- Tested on macOS with Claude Code. Other agents were not tried.

## Similar tools

A search in December 2026 found tools that put variants of instruction files side by side, such as [MDredd](https://www.npmjs.com/package/mdredd), [clawmark](https://github.com/emiliolugo/clawmark) and [skill-ab-eval](https://github.com/cskwork/skill-ab-eval). [agent-regress-cli](https://pypi.org/project/agent-regress-cli/) compares two agent versions with a p value and a bootstrap interval, and `claude plugin eval` compares a plugin with no plugin. If you want a browser view, a judge model or SWE-bench tasks, look there. gyeonjugi is about the decision: how many runs, tested task by task, and when to say it cannot tell.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest -n auto
```

The tool uses only the Python standard library, version 3.11 or later. MIT license.
