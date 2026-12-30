"""Read gyeonjugi.toml and refuse anything unclear before money is spent."""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FILE = "gyeonjugi.toml"
# The prompt goes in on standard input, so it needs no quoting on any system.
AGENT = ["claude", "-p", "--output-format", "json", "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config", "--permission-mode", "acceptEdits"]
NAME = re.compile(r"[\w.-]+")
# Written by Finder, Explorer or Python without anyone changing the setup.
LITTER = {".DS_Store", "Thumbs.db", "__pycache__"}


class ConfigError(ValueError):
    pass


def files_in(folder: Path, linked: bool = False, above: tuple[Path, ...] = ()):
    """Every file that is copied from a folder, and whether a link leads to it. Links to folders are followed, as copying does."""
    real = folder.resolve()
    if real in above:
        raise ConfigError(f"{folder} is a link to a folder that holds it, so it cannot be copied. Remove the link.")
    for f in folder.iterdir():
        through = linked or f.is_symlink()
        if f.name in LITTER:
            continue
        if f.is_dir():
            yield from files_in(f, through, (*above, real))
        elif f.is_file():
            yield f, through


@dataclass
class Task:
    name: str
    prompt: str
    check: str | list[str]
    start: Path | None = None
    check_files: Path | None = None


@dataclass
class Variant:
    name: str
    files: Path | None = None
    args: list[str] = field(default_factory=list)


@dataclass
class Config:
    path: Path
    tasks: list[Task]
    variants: list[Variant]  # the baseline comes first
    agent: list[str]
    results: Path
    work_dir: Path | None = None
    runs: int = 5
    jobs: int = 2
    seed: int = 1
    timeout: float = 300.0
    max_time: float | None = None
    max_cost_usd: float | None = None
    alpha: float = 0.05
    looks: int = 2
    min_effect: float = 0.2

    @property
    def baseline(self) -> Variant:
        return self.variants[0]

    @property
    def level(self) -> float:
        """The error rate spent on one look."""
        return self.alpha / self.looks

    def fingerprint(self, task: Task, variant: Variant) -> str:
        """Changes when anything that could change the outcome changes."""
        h = hashlib.sha256(repr((self.agent, self.timeout, task.prompt, task.check, variant.args)).encode())
        for folder in (task.start, task.check_files, variant.files):
            h.update(b"\0folder")
            for f, linked in sorted(files_in(folder)) if folder else []:
                data = f.read_bytes()
                # Version 0.1.0 could leave linked files out of the copies, so its runs with links must not match.
                h.update(b"\0link" * linked + f"\0{f.relative_to(folder).as_posix()}\0{len(data)}\0".encode() + data)
        return h.hexdigest()[:16]


def seconds(value, key: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh]?)", str(value).strip())
    if not m or float(m[1]) <= 0:
        raise ConfigError(f'{key} must be a time such as 90, "90s", "5m" or "1h", not {value!r}.')
    return float(m[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[m[2]]


def _number(top: dict, key: str, default, kind, low, high):
    v = top.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int if kind is int else (int, float)) or not low <= v <= high:
        raise ConfigError(f"{key} must be a {'whole ' if kind is int else ''}number from {low} to {high}, not {v!r}.")
    return kind(v)


def _strings(v, where: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{where} must be a list of strings.")
    return v


def _known(d: dict, allowed: set[str], where: str) -> None:
    if extra := sorted(set(d) - allowed):
        raise ConfigError(f"{where} has an unknown setting: {', '.join(extra)}. Known: {', '.join(sorted(allowed))}.")


def _names(items: list, what: str) -> None:
    seen = set()
    for x in items:
        if not isinstance(x.name, str) or not NAME.fullmatch(x.name):
            raise ConfigError(f"Each {what} needs a name made of letters, digits, dots, hyphens or underscores, not {x.name!r}.")
        if x.name.casefold() in seen:
            raise ConfigError(f"Two {what}s are called {x.name}.")
        seen.add(x.name.casefold())


def load(path: str | Path = FILE) -> Config:
    path = Path(path).resolve()
    if not path.is_file():
        raise ConfigError(f"There is no {path.name} in {path.parent}. Start with: gyeonjugi init")
    try:
        top = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path.name} cannot be read: {e}") from e
    _known(top, {"task", "variant", "agent", "baseline", "results", "work_dir", "runs", "jobs", "seed", "timeout", "max_time", "max_cost_usd", "alpha", "looks", "min_effect"}, path.name)

    def folder(value, where: str) -> Path | None:
        if value is None:
            return None
        p = path.parent / str(value)
        if not p.is_dir():
            raise ConfigError(f"{where}: there is no folder {value}.")
        return p

    tasks, variants = [], []
    for key in ("task", "variant"):
        if not isinstance(top.get(key, []), list) or not all(isinstance(x, dict) for x in top.get(key, [])):
            raise ConfigError(f"Write each {key} as its own [[{key}]] section.")
    for i, t in enumerate(top.get("task", []), 1):
        where = f"Task {t.get('name', i)}"
        _known(t, {"name", "start", "prompt", "check", "check_files"}, where)
        if not isinstance(t.get("prompt"), str) or not t["prompt"].strip():
            raise ConfigError(f"{where} needs a prompt.")
        check = t.get("check")
        if not check or not isinstance(check, str):
            check = _strings(check or None, f"{where}: check (a command that exits with 0 when the task was done)")
        tasks.append(Task(t.get("name"), t["prompt"], check, folder(t.get("start"), where), folder(t.get("check_files"), where)))
    for i, v in enumerate(top.get("variant", []), 1):
        where = f"Variant {v.get('name', i)}"
        _known(v, {"name", "files", "args"}, where)
        variants.append(Variant(v.get("name"), folder(v.get("files"), where), _strings(v.get("args", []), f"{where}: args")))
    if not tasks:
        raise ConfigError("There are no tasks. Add a [[task]] section.")
    if len(variants) < 2:
        raise ConfigError("At least two [[variant]] sections are needed for a comparison.")
    _names(tasks, "task")
    _names(variants, "variant")
    base = top.get("baseline", variants[0].name)
    if base not in [v.name for v in variants]:
        raise ConfigError(f"The baseline {base!r} is not one of the variants.")
    variants.sort(key=lambda v: v.name != base)
    agent = _strings(top.get("agent", AGENT), "agent")
    if not agent:
        raise ConfigError("agent must name a command.")
    results = path.parent / str(top.get("results", "gyeonjugi-results"))
    if path.parent.is_relative_to(results.resolve()):
        raise ConfigError(f"results must name a folder of its own, not one that holds {path.name}.")
    work_dir = folder(top.get("work_dir"), "work_dir")
    for f in [t.start for t in tasks] + [t.check_files for t in tasks] + [v.files for v in variants]:
        if f and results.resolve().is_relative_to(f.resolve()):
            raise ConfigError(f"The results folder lies inside {f.name}, which is copied for every run. Choose another place with results.")
        if f and work_dir and work_dir.resolve().is_relative_to(f.resolve()):
            raise ConfigError(f"work_dir lies inside {f.name}, which is copied for every run. Choose another folder.")
    return Config(
        path=path,
        tasks=tasks,
        variants=variants,
        agent=agent,
        results=results,
        work_dir=work_dir,
        runs=_number(top, "runs", 5, int, 1, 1000),
        jobs=_number(top, "jobs", 2, int, 1, 64),
        seed=_number(top, "seed", 1, int, 0, 2**31),
        timeout=seconds(top.get("timeout", "5m"), "timeout"),
        max_time=seconds(top["max_time"], "max_time") if "max_time" in top else None,
        max_cost_usd=_number(top, "max_cost_usd", 0, float, 0, 1e6) if "max_cost_usd" in top else None,
        alpha=_number(top, "alpha", 0.05, float, 0.0001, 0.5),
        looks=_number(top, "looks", 2, int, 1, 20),
        min_effect=_number(top, "min_effect", 0.2, float, 0.01, 1.0),
    )
