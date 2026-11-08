"""Shared helpers for checkpoint 5 acceptance tests (no tests here)."""
import json

from conftest import run_sith
from cp4_helpers import make_project, pos  # noqa: F401


def refactor(*args):
    """Run a refactoring command expected to succeed; return parsed JSON."""
    r = run_sith(*args)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    assert "changed_files" in data
    assert "renames" in data
    assert isinstance(data["changed_files"], dict)
    assert isinstance(data["renames"], dict)
    return data


def refactor_fail(*args):
    r = run_sith(*args)
    assert r.returncode == 1, (
        f"expected exit 1, got {r.returncode}; stdout={r.stdout!r}")
    # No partial edit output must be emitted.
    assert "changed_files" not in r.stdout
    assert "+++" not in r.stdout
    return r


def rename(root, rel, needle, new_name, occurrence=-1, offset=0, diff=False):
    path = root / rel
    line, col = pos(path.read_text(encoding="utf-8"), needle, occurrence,
                    offset)
    args = ["rename", path, line, col, "--new-name", new_name,
            "--project", root]
    if diff:
        args.append("--diff")
    return args


def changed(data, root=None):
    """Normalize changed_files keys to forward-slash relative paths."""
    return {k.replace("\\", "/"): v for k, v in data["changed_files"].items()}


def exec_namespace(src):
    ns = {}
    exec(compile(src, "<test>", "exec"), ns)
    return ns
