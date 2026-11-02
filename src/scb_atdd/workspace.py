"""Workspace lifecycle mirroring upstream SlopCodeBench semantics.

Upstream (slop-code-bench @ af5a9cbc) keeps ONE live workspace per trajectory
across checkpoints (``.venv`` included, hence the "keep using the same virtual
environment" prompt). After each checkpoint it extracts a *snapshot* that
excludes ignore globs, and evaluates that snapshot. We do the same:

* ignore globs = ``SnapshotConfig.ignore_globs`` (execution/models.py)
  + ``tests/assets`` + every static-asset save path (``get_ignore_globs``);
* matching = ``fnmatch`` of the full relative path and of ``./<path>``,
  directories tested with a trailing ``/`` and pruned (execution/snapshot.py
  ``_matches_any`` / ``_walk_candidates``);
* restore (resume only) = copy snapshot back, re-materialize static assets
  (``Session.restore_from_snapshot_dir``).
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
from collections.abc import Iterable
from pathlib import Path

# upstream SnapshotConfig.ignore_globs default
BASE_IGNORE_GLOBS = frozenset({
    "*.pyc", "__pycache__/*", "venv/*", ".venv/*", ".evaluation_tests/*",
    ".ruff_cache/*", ".pytest_cache/*", ".mypy_cache/*", ".opencode/*", ".claude/*",
    "node_modules/*",
})
EVALUATION_TESTS_DIR = ".evaluation_tests"  # upstream WORKSPACE_TEST_DIR


class SnapshotError(RuntimeError):
    pass


def snapshot_ignore_globs(static_assets: dict[str, tuple[Path, Path]] | None = None) -> frozenset[str]:
    """``static_assets``: name -> (absolute source path, workspace save path)."""
    globs = set(BASE_IGNORE_GLOBS) | {"tests/assets", "tests/assets/*"}
    for source, save in (static_assets or {}).values():
        save_path = Path(save).as_posix().rstrip("/")
        if Path(source).is_dir():
            globs.update({save_path, f"{save_path}/*"})
        else:
            globs.add(save_path)
    return frozenset(globs)


def _matches_any(patterns: Iterable[str], rel_posix: str) -> bool:
    candidates = (rel_posix, f"./{rel_posix}")
    return any(fnmatch.fnmatch(c, p) for p in patterns for c in candidates)


def iter_files(root: Path, ignore_globs: Iterable[str] = BASE_IGNORE_GLOBS):
    """Yield (relative posix path, absolute path) for snapshot-included files, sorted."""
    globs = tuple(ignore_globs)
    out = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if not _matches_any(globs, (base / d).relative_to(root).as_posix() + "/")
        )
        for name in filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if not _matches_any(globs, rel):
                out.append((rel, p))
    yield from sorted(out)


def _file_digest(p: Path) -> str:
    if p.is_symlink():
        return "symlink:" + os.readlink(p)
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(root: Path, *, per_file: bool = False, ignore_globs: Iterable[str] = BASE_IGNORE_GLOBS):
    """sha256 over (relative path, content hash) pairs, or the per-file map."""
    files = {rel: _file_digest(p) for rel, p in iter_files(root, ignore_globs)}
    if per_file:
        return files
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode() + b"\0" + files[rel].encode() + b"\n")
    return h.hexdigest()


def tree_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Sorted paths added, removed or modified, prefixed with A/D/M."""
    out = []
    for rel in sorted(set(before) | set(after)):
        if rel not in before:
            out.append(f"A {rel}")
        elif rel not in after:
            out.append(f"D {rel}")
        elif before[rel] != after[rel]:
            out.append(f"M {rel}")
    return out


def materialize_assets(workspace: Path, static_assets: dict[str, tuple[Path, Path]]) -> None:
    """Copy public static assets into the workspace (upstream agent-infer mode)."""
    for source, save in static_assets.values():
        target = workspace / save
        if Path(source).is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def take_snapshot(workspace: Path, dest: Path, ignore_globs: Iterable[str]) -> tuple[str, list[str]]:
    """Copy snapshot-included files to ``dest`` atomically. Returns (digest, skipped symlinks).

    Symlinks are never copied: a link could point at protected material and
    would be followed by the evaluator.
    """
    globs = frozenset(ignore_globs)
    if dest.exists():
        raise SnapshotError(f"snapshot destination already exists: {dest}")
    tmp = dest.with_name(dest.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    skipped = []
    for rel, src in iter_files(workspace, globs):
        if src.is_symlink():
            skipped.append(rel)
            continue
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    tmp.mkdir(parents=True, exist_ok=True)
    if (tmp / EVALUATION_TESTS_DIR).exists():  # defence in depth; also ignored by globs
        raise SnapshotError(f"{EVALUATION_TESTS_DIR}/ found in snapshot")
    os.replace(tmp, dest)
    return tree_digest(dest, ignore_globs=()), skipped


def reset_workspace(workspace: Path) -> None:
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)


def restore_snapshot(snapshot: Path | None, workspace: Path, static_assets: dict[str, tuple[Path, Path]]) -> None:
    """Fresh workspace = previous snapshot (if any) + static assets."""
    reset_workspace(workspace)
    if snapshot is not None:
        shutil.copytree(snapshot, workspace, dirs_exist_ok=True, symlinks=True)
    materialize_assets(workspace, static_assets)
