"""Read-only access to the pinned upstream clones (runner + problem corpus).

Nothing here imports or executes upstream code. Problem metadata is read from
``config.yaml`` files; hidden material is enumerated so the harness can keep it
out of the agent zone and detect leaks.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Directories of a problem that must never reach an agent workspace.
HIDDEN_DIRS = ("tests", "solution", "solutions")


@dataclass(frozen=True)
class PinnedRepo:
    key: str
    name: str
    url: str
    commit: str


def load_lock(lock_path: Path) -> dict[str, PinnedRepo]:
    data = yaml.safe_load(lock_path.read_text())
    return {
        key: PinnedRepo(key, entry["name"], entry["url"], entry["commit"])
        for key, entry in data.items()
    }


def git_head(repo_dir: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def git_is_dirty(repo_dir: Path) -> bool:
    out = subprocess.run(
        ["git", "-C", str(repo_dir), "status", "--porcelain"],
        capture_output=True, text=True, check=False, timeout=30,
    )
    return bool(out.stdout.strip())


def verify_pins(upstream_dir: Path, lock_path: Path) -> list[str]:
    """Return problems with the upstream clones (empty list = pinned and clean)."""
    if not lock_path.is_file():
        return [f"lock file missing: {lock_path}"]
    problems = []
    for repo in load_lock(lock_path).values():
        path = upstream_dir / repo.name
        head = git_head(path)
        if head is None:
            problems.append(f"{repo.name}: not cloned at {path} (run scripts/fetch_upstream.sh)")
        elif head != repo.commit:
            problems.append(f"{repo.name}: HEAD {head[:12]} != pinned {repo.commit[:12]}")
        elif git_is_dirty(path):
            problems.append(f"{repo.name}: working tree has local modifications")
    return problems


def tree_sha256(root: Path) -> str:
    """Content hash of a problem root: every file's relative path and bytes, in sorted order."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(root).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def problems_lock_data(problems_dir: Path) -> dict:
    problems = list_problems(problems_dir)
    return {"tree_sha256": tree_sha256(problems_dir), "problem_count": len(problems),
            "checkpoint_count": sum(len(p.checkpoints) for p in problems),
            "problems": {p.name: len(p.checkpoints) for p in problems}}


def verify_problems_lock(problems_dir: Path, lock_path: Path) -> list[str]:
    """Problems with an in-repository problem root (empty list = matches its lock)."""
    if not problems_dir.is_dir():
        return [f"problems dir missing: {problems_dir}"]
    if not lock_path.is_file():
        return [f"problems lock missing: {lock_path} (run `scb-atdd lock-problems`)"]
    locked = (yaml.safe_load(lock_path.read_text()) or {}).get("tree_sha256")
    actual = tree_sha256(problems_dir)
    return [] if locked == actual else [f"{problems_dir.name}: content {actual[:12]} != locked {str(locked)[:12]}"]


@dataclass(frozen=True)
class ProblemInfo:
    name: str
    path: Path
    entry_file: str
    difficulty: str | None
    checkpoints: tuple[str, ...]  # ordered
    # name -> (absolute source path, workspace-relative save path)
    static_assets: dict[str, tuple[Path, Path]]
    # checkpoint name -> ticket metadata (long-horizon problems: tickets.yaml); empty otherwise
    tickets: dict[str, dict] = field(default_factory=dict)


def _checkpoint_order(item: tuple[str, dict]) -> tuple[int, str]:
    name, cfg = item
    return (int((cfg or {}).get("order", 0)), name)


def load_problem(problem_dir: Path) -> ProblemInfo:
    cfg = yaml.safe_load((problem_dir / "config.yaml").read_text())
    cps = cfg.get("checkpoints") or {}
    if isinstance(cps, list):  # list form is also accepted upstream
        names = [c if isinstance(c, str) else c.get("name") for c in cps]
    else:
        names = [n for n, _ in sorted(cps.items(), key=_checkpoint_order)]
    assets = {}
    for name, spec in (cfg.get("static_assets") or {}).items():
        spec = spec or {}
        rel = Path(spec.get("path", name))
        save = Path(spec.get("save_path") or rel)
        if save.is_absolute() or ".." in save.parts or ".." in rel.parts:
            raise ValueError(f"{problem_dir.name}: static asset {name!r} escapes the problem/workspace")
        assets[name] = (problem_dir / rel, save)
    tickets = {}
    if (problem_dir / "tickets.yaml").is_file():
        for t in yaml.safe_load((problem_dir / "tickets.yaml").read_text()) or []:
            tickets[f"checkpoint_{t['checkpoint']}"] = {"id": str(t.get("id")), "type": t.get("type"),
                                                        "rewrites": list(t.get("rewrites") or [])}
    return ProblemInfo(
        tickets=tickets,
        name=cfg.get("name", problem_dir.name),
        path=problem_dir,
        entry_file=str(cfg.get("entry_file", "")),
        difficulty=cfg.get("difficulty"),
        checkpoints=tuple(names),
        static_assets=assets,
    )


def load_problem_by_name(problems_root: Path, name: str) -> ProblemInfo:
    d = problems_root / name
    if not (d / "config.yaml").is_file():
        raise KeyError(f"unknown problem {name!r} in {problems_root}")
    return load_problem(d)


def list_problems(problems_root: Path) -> list[ProblemInfo]:
    return [
        load_problem(d)
        for d in sorted(problems_root.iterdir())
        if d.is_dir() and (d / "config.yaml").is_file()
    ]


_CP_RE = re.compile(r"^checkpoint_(\d+)\.md$")


def hidden_files(problem: ProblemInfo, current_checkpoint: str) -> list[Path]:
    """Every file the agent must not see while working on ``current_checkpoint``.

    Hidden tests, reference solutions, and specs of *future* checkpoints.
    """
    files: list[Path] = []
    for d in HIDDEN_DIRS:
        root = problem.path / d
        if root.is_dir():
            files += [p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    if current_checkpoint not in problem.checkpoints:
        raise KeyError(f"{problem.name}: unknown checkpoint {current_checkpoint}")
    later = problem.checkpoints[problem.checkpoints.index(current_checkpoint) + 1:]
    files += [problem.path / f"{cp}.md" for cp in later if (problem.path / f"{cp}.md").is_file()]
    return sorted(files)
