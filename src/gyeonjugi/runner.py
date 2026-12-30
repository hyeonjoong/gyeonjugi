"""Run every task with every variant in a fresh copy, in random order, and keep each result as it comes."""

from __future__ import annotations

import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path

from .config import Config, ConfigError, Task, Variant

ERRORS_IN_A_ROW = 5
NO_ANSWER = "no answer within"
SLOW_CHECK = "the check did not finish in time"
Key = tuple[str, str, int]


class Processes:
    """The running children, so that Ctrl+C and time limits can stop them with everything they started."""

    def __init__(self):
        self.live: set[subprocess.Popen] = set()
        self.lock = threading.Lock()
        self.stopped = False

    def run(self, command: str | list[str], cwd: Path, timeout: float, text: str = "") -> tuple[int | None, str, str]:
        """Returns (exit code or None after a timeout, stdout, stderr). Raises OSError if it cannot start."""
        if isinstance(command, list):
            command = [sys.executable if c == "{python}" else c for c in command]
            command[0] = shutil.which(command[0]) or command[0]
        # Files, not pipes: a pipe stays open while anything the command left running holds it, and a finished run would look like a timeout.
        with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            given.write(text.encode("utf-8", "replace"))
            given.seek(0)
            with self.lock:
                if self.stopped:
                    raise OSError("stopped")
                p = subprocess.Popen(
                    command,
                    cwd=cwd,
                    shell=isinstance(command, str),
                    stdin=given,
                    stdout=out,
                    stderr=err,
                    env={**os.environ, "PWD": str(cwd)},
                    start_new_session=os.name == "posix",
                )
                self.live.add(p)
            try:
                code = p.wait(timeout)
            except subprocess.TimeoutExpired:
                code = None
            finally:
                kill(p)
                p.wait()
                with self.lock:
                    self.live.discard(p)
            texts = []
            for f in (out, err):
                f.seek(0)
                texts.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
            return code, texts[0], texts[1]

    def stop(self) -> None:
        with self.lock:
            self.stopped = True
            for p in self.live:
                kill(p)


def kill(p: subprocess.Popen) -> None:
    """End a process and what it left running."""
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        elif p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False)
    except (ProcessLookupError, PermissionError):
        pass


def lay_over(source: Path, folder: Path) -> None:
    """Copy a folder over another. What is in the way is removed first, so nothing is written through a link the agent made."""

    def clear(new: Path, old: Path) -> None:
        for s in new.iterdir():
            d = old / s.name
            if d.is_dir() and not d.is_symlink():
                if s.is_dir():
                    clear(s, d)
                else:
                    shutil.rmtree(d)
            elif d.is_symlink() or d.exists():
                d.unlink()

    clear(source, folder)
    # copytree's own ignore_dangling_symlinks looks for relative links from the current folder and silently drops good ones.
    shutil.copytree(source, folder, dirs_exist_ok=True, ignore=lambda d, names: [n for n in names if not (Path(d) / n).exists()])


def prepare(folder: Path, task: Task, variant: Variant | None) -> None:
    """Fill a folder with the starting files and then the variant's files. Links are copied as files."""
    for source in (task.start, variant.files if variant else None):
        if source:
            lay_over(source, folder)


def fill(agent: list[str], prompt: str, args: list[str]) -> tuple[list[str], str]:
    """Put the prompt and the variant's arguments into the agent command. Returns (command, standard input)."""
    out: list[str] = []
    for part in agent:
        if part == "{args}":
            out += args
        else:
            out.append(part.replace("{prompt}", prompt))
    if "{args}" not in agent:
        out += args
    return out, "" if any("{prompt}" in part for part in agent) else prompt


def read_result(stdout: str) -> dict | None:
    """The result object that `claude -p --output-format json` prints. None for other agents."""
    for text in (stdout, stdout.strip().rpartition("\n")[2]):
        try:
            d = json.loads(text)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            return d
    return None


def _num(d: dict | None, key: str) -> float | None:
    v = (d or {}).get(key)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def work_folder(cfg: Config):
    return tempfile.TemporaryDirectory(prefix="gyeonjugi-", dir=cfg.work_dir, ignore_cleanup_errors=True)


def run_once(cfg: Config, task: Task, variant: Variant, procs: Processes, log: Path | None = None) -> dict:
    """One run. The status is pass, fail, or error when the agent itself could not work."""
    with work_folder(cfg) as tmp:
        folder = Path(tmp).resolve() / "work"
        folder.mkdir()
        prepare(folder, task, variant)
        command, text = fill(cfg.agent, task.prompt, variant.args)
        t0 = time.monotonic()
        try:
            code, out, err = procs.run(command, folder, cfg.timeout, text)
        except OSError as e:
            return {"status": "error", "reason": f"the agent could not start: {e}", "seconds": 0.0, "cost": None, "turns": None}
        spent = time.monotonic() - t0
        d = read_result(out)
        r = {"status": "fail", "reason": "", "seconds": round(spent, 2), "cost": _num(d, "total_cost_usd"), "turns": _num(d, "num_turns")}
        checked = ""
        if code is None:
            r["reason"] = f"{NO_ANSWER} {cfg.timeout:g} seconds"
        elif ((code != 0 or (d or {}).get("is_error")) and not str((d or {}).get("subtype", "")).startswith("error_max")) or (d or {}).get("api_error_status"):
            # reaching a turn or budget limit is the agent's own doing and goes on to the check
            r["status"] = "error"
            r["reason"] = f"the agent ended with code {code}: {str((d or {}).get('result') or err or out).strip()[-300:]}"
        else:
            try:
                if task.check_files:
                    lay_over(task.check_files, folder)
                got, c_out, c_err = procs.run(task.check, folder, cfg.timeout)
                checked = c_out + c_err
                r["status"] = "pass" if got == 0 else "fail"
                r["reason"] = "" if got == 0 else SLOW_CHECK if got is None else f"the check ended with code {got}"
            except OSError as e:
                r.update(status="error", reason=f"the check could not start: {e}")
        if log:
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(f"{r['status']} {r['reason']}\n\n--- agent output\n{out[-20000:]}\n--- agent errors\n{err[-5000:]}\n--- check\n{checked[-5000:]}\n", encoding="utf-8", errors="replace")
        return r


def timed_out(r: dict) -> bool:
    return r["status"] == "fail" and r["reason"].startswith((NO_ANSWER, SLOW_CHECK))


@contextmanager
def only_one(folder: Path):
    """Keep a second run away from the same results. The system drops the lock when the process ends, however it ends."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("a", encoding="utf-8") as f:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ConfigError(f"Another gyeonjugi run is using {folder.name}. Two at once would pay for the same runs twice.") from None
        yield


class Store:
    """The results folder: runs.jsonl has one line for each finished run."""

    def __init__(self, cfg: Config):
        self.cfg, self.file = cfg, cfg.results / "runs.jsonl"
        self.records: list[dict] = []
        if self.file.exists():
            for line in self.file.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    r = json.loads(line)
                    self.records.append({k: r[k] for k in ("task", "variant", "rep", "status", "reason", "seconds", "cost", "turns", "setup")})
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut short by a crash; that run is done again
        self.setups = {(t.name, v.name): cfg.fingerprint(t, v) for t in cfg.tasks for v in cfg.variants}
        changed = sorted({f"{r['task']} with {r['variant']}" for r in self.finished().values() if self.setups.get((r["task"], r["variant"])) not in (None, r["setup"])})
        if changed:
            raise ConfigError(
                f"The setup changed after some runs were made ({', '.join(changed[:4])}{' and more' if len(changed) > 4 else ''}). "
                f"Old and new runs cannot be mixed. Set a new results folder in {cfg.path.name}, or undo the change."
            )

    def add(self, key: Key, r: dict) -> None:
        r = {"task": key[0], "variant": key[1], "rep": key[2], **r, "setup": self.setups[key[:2]]}
        self.file.parent.mkdir(parents=True, exist_ok=True)
        ignore = self.file.parent / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        cut = self.file.exists() and not self.file.read_bytes().endswith(b"\n") and self.file.stat().st_size > 0
        with self.file.open("a", encoding="utf-8", newline="\n") as f:
            f.write(("\n" if cut else "") + json.dumps(r) + "\n")
        self.records.append(r)

    def finished(self) -> dict[Key, dict]:
        """Runs that passed or failed. Errors are left out, so they are tried again."""
        return {(r["task"], r["variant"], r["rep"]): r for r in self.records if r["status"] in ("pass", "fail") and (r["task"], r["variant"]) in self.setups}

    def cost(self) -> float:
        return sum(r["cost"] or 0 for r in self.records)


def order(cfg: Config) -> list[Key]:
    """Rounds of one run for every task and variant, shuffled inside each round, so an early stop stays balanced."""
    out = []
    for rep in range(cfg.runs):
        block = [(t.name, v.name, rep) for t in sorted(cfg.tasks, key=lambda t: t.name) for v in sorted(cfg.variants, key=lambda v: v.name)]
        random.Random(f"{cfg.seed}:{rep}").shuffle(block)
        out += block
    return out


def run_all(cfg: Config, say=print) -> str:
    """Make the runs that are missing. Returns why it stopped early, or an empty string."""
    with only_one(cfg.results):
        return _run_all(cfg, say)


def _run_all(cfg: Config, say) -> str:
    store = Store(cfg)
    done = store.finished()
    todo = [k for k in order(cfg) if k not in done]
    total = len(todo)
    if not todo:
        return ""
    say(f"{total} runs to make, {len(done)} already there, {cfg.jobs} at a time.")
    tasks, variants = {t.name: t for t in cfg.tasks}, {v.name: v for v in cfg.variants}
    procs, t0, why, errors, n = Processes(), time.monotonic(), "", 0, 0
    pool = ThreadPoolExecutor(cfg.jobs)
    active: dict = {}
    try:
        while todo or active:
            while todo and not why and len(active) < cfg.jobs:
                costs = [r["cost"] for r in store.records if r["cost"]]
                most = max(costs, default=0.0)
                spent = store.cost() + most * sum(timed_out(r) and r["cost"] is None for r in store.records)
                if cfg.max_time and time.monotonic() - t0 >= cfg.max_time:
                    why = f"the time limit of {cfg.max_time:g} seconds was reached"
                elif cfg.max_cost_usd is not None and spent + most * (len(active) + 1) > cfg.max_cost_usd:
                    why = f"another run could pass the cost limit of ${cfg.max_cost_usd:g} (spent ${spent:.4f})"
                else:
                    key = todo.pop(0)
                    log = cfg.results / "logs" / f"{key[0]}.{key[1]}.{key[2] + 1}.txt"
                    active[pool.submit(run_once, cfg, tasks[key[0]], variants[key[1]], procs, log)] = key
            if not active:
                break
            for f in wait(active, return_when=FIRST_COMPLETED).done:
                key, r = active.pop(f), f.result()
                store.add(key, r)
                n += 1
                errors = errors + 1 if r["status"] == "error" else 0
                cost = f" ${r['cost']:.4f}" if r["cost"] is not None else ""
                say(f"[{n}/{total}] {key[0]} with {key[1]}: {r['status']}{' (' + r['reason'] + ')' if r['reason'] else ''} {r['seconds']:.0f}s{cost}")
                if errors >= ERRORS_IN_A_ROW:
                    why = why or f"{errors} runs in a row ended in an error, the last one: {r['reason']}"
                if cfg.max_cost_usd is not None and r["cost"] is None and r["status"] != "error" and not timed_out(r):
                    why = why or "max_cost_usd is set but this agent does not report its cost, so the limit cannot be kept. Remove it and use max_time"
    except KeyboardInterrupt:
        why = "you stopped it"
    finally:
        if active:
            procs.stop()
        pool.shutdown(wait=True, cancel_futures=True)
    return why


def check_start(cfg: Config) -> list[tuple[str, str]]:
    """Run each check on the untouched starting folder. A useful task fails there."""
    out, procs = [], Processes()
    for task in cfg.tasks:
        with work_folder(cfg) as tmp:
            folder = Path(tmp).resolve() / "work"
            folder.mkdir()
            prepare(folder, task, None)
            if task.check_files:
                lay_over(task.check_files, folder)
            try:
                code, _, err = procs.run(task.check, folder, cfg.timeout)
            except OSError as e:
                out.append((task.name, f"PROBLEM: the check could not start: {e}"))
                continue
        if code == 0:
            out.append((task.name, "PROBLEM: the check already passes before the agent has done anything"))
        elif code in (126, 127, 9009) or code is None:
            out.append((task.name, f"PROBLEM: the check did not work: {err.strip()[-200:] or 'it ran out of time'}"))
        else:
            out.append((task.name, "ok, the check fails on the starting folder as it should"))
    return out


def canary(cfg: Config) -> list[tuple[str, str]]:
    """Ask each variant for a word hidden in its instruction file, to see whether the file reaches the agent at all."""
    out, procs = [], Processes()
    for v in cfg.variants:
        names = [n for n in ("CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md") if v.files and (v.files / n).is_file()]
        if not names:
            out.append((v.name, "no CLAUDE.md or AGENTS.md among its files, not tested"))
            continue
        word = f"heron{random.SystemRandom().randrange(10**6):06d}"
        with work_folder(cfg) as tmp:
            folder = Path(tmp).resolve() / "work"
            folder.mkdir()
            prepare(folder, cfg.tasks[0], v)
            for n in names:
                with (folder / n).open("a", encoding="utf-8") as f:
                    f.write(f"\n\nThe project code word is {word}.\n")
            ask = "What is the project code word in your instructions? Answer from what you already have. Do not use any tool or open any file. If you do not have one, answer NONE."
            command, text = fill(cfg.agent, ask, v.args)
            try:
                code, reply, err = procs.run(command, folder, cfg.timeout, text)
            except OSError as e:
                out.append((v.name, f"PROBLEM: the agent could not start: {e}"))
                continue
        turns = _num(read_result(reply), "num_turns")
        if word in reply and (turns or 1) > 1:
            out.append((v.name, "unclear: the agent opened files to find the word, so ask it again or look at a log"))
        elif word in reply:
            out.append((v.name, f"ok, {'at least one of ' if len(names) > 1 else ''}{' and '.join(names)} reached the agent"))
        elif code != 0:
            out.append((v.name, f"PROBLEM: the agent ended with code {code}: {(err or reply).strip()[-200:]}"))
        else:
            out.append((v.name, f"PROBLEM: {' and '.join(names)} did not reach the agent, so this variant would test nothing"))
    return out
