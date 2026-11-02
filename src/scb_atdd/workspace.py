"""Deterministic workspace digests and change sets.

P1 needs only content fingerprints for the invocation contract; snapshot
persistence between checkpoints is P2 and will reuse upstream's snapshot
semantics (same ignore globs).
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path

# Mirrors upstream SnapshotConfig.ignore_globs
# (slop-code-bench src/slop_code/execution/models.py).
IGNORE_GLOBS = (
    "*.pyc", "__pycache__/*", "venv/*", ".venv/*", ".evaluation_tests/*",
    ".ruff_cache/*", ".pytest_cache/*", ".mypy_cache/*", ".opencode/*", ".claude/*",
    "node_modules/*",
)


def _ignored(rel: str) -> bool:
    parts = rel.split("/")
    prefixes = ["/".join(parts[i:]) for i in range(len(parts))]
    return any(fnmatch.fnmatch(p, g) for g in IGNORE_GLOBS for p in prefixes)


def iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if not _ignored(rel):
                yield rel, p


def _file_digest(p: Path) -> str:
    if p.is_symlink():
        return "symlink:" + os.readlink(p)
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(root: Path, *, per_file: bool = False):
    """sha256 over (relative path, content hash) pairs, or the per-file map."""
    files = {rel: _file_digest(p) for rel, p in iter_files(root)}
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
