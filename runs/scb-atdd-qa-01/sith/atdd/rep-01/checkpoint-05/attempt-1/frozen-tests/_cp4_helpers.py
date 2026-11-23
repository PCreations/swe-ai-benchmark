"""Shared helpers for checkpoint 4 acceptance tests (signatures, references,
search, names, stubs)."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
TIMEOUT = 50

SIG_FIELDS = {"name", "params", "index", "description", "docstring"}
REF_FIELDS = {"module_path", "line", "column", "is_definition"}


def run(args, cwd):
    return subprocess.run(
        [sys.executable, SITH] + [str(a) for a in args],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(cwd),
    )


def make(root, files):
    for rel, content in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
    return root


def locate(path, line, token, occurrence=0, offset=0):
    text = path.read_text(encoding="utf-8").split("\n")[line - 1]
    col = -1
    for _ in range(occurrence + 1):
        col = text.index(token, col + 1)
    return col + offset


def end_of(path, line):
    text = path.read_text(encoding="utf-8").split("\n")[line - 1]
    return len(text)


def run_json(args, cwd):
    proc = run(args, cwd)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def extract_list(data, key):
    """Return the result list. Prefer `key`; otherwise accept a JSON object
    with a single list-valued field, or a bare JSON array."""
    if isinstance(data, list):
        return data
    assert isinstance(data, dict), data
    if key in data:
        assert isinstance(data[key], list), data
        return data[key]
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def signatures(root, rel, line, col=None, project=None):
    path = root.joinpath(*rel.split("/"))
    if col is None:
        col = end_of(path, line)
    args = ["signatures", path, line, col]
    if project is not None:
        args += ["--project", project]
    data = run_json(args, root)
    assert isinstance(data, dict) and "signatures" in data, data
    sigs = data["signatures"]
    for s in sigs:
        assert set(s.keys()) == SIG_FIELDS, s
    return sigs


def references(root, rel, line, token, occurrence=0, scope=None,
               project=None):
    path = root.joinpath(*rel.split("/"))
    col = locate(path, line, token, occurrence)
    args = ["references", path, line, col]
    if scope is not None:
        args += ["--scope", scope]
    if project is not None:
        args += ["--project", project]
    refs = extract_list(run_json(args, root), "references")
    for r in refs:
        assert set(r.keys()) == REF_FIELDS, r
    return refs


def search(root, query, project=None):
    args = ["search", query]
    args += ["--project", project if project is not None else root]
    res = extract_list(run_json(args, root), "definitions")
    for r in res:
        assert {"name", "type", "full_name", "module_path", "line",
                "column", "description"} <= set(r.keys()), r
        assert "docstring" not in r, r
    return res


def names_cmd(root, rel, all_scopes=False, project=None):
    path = root.joinpath(*rel.split("/"))
    args = ["names", path]
    if all_scopes:
        args.append("--all-scopes")
    if project is not None:
        args += ["--project", project]
    res = extract_list(run_json(args, root), "names")
    for r in res:
        assert {"name", "type", "full_name", "module_path", "line",
                "column", "description", "is_definition"} <= set(r.keys()), r
        assert r["is_definition"] is True
    return res


def infer_defs(root, rel, line, col, project=None, cmd="infer",
               follow=False):
    path = root.joinpath(*rel.split("/"))
    args = [cmd, path, line, col]
    if project is not None:
        args += ["--project", project]
    if follow:
        args.append("--follow-imports")
    return run_json(args, root)["definitions"]


def completions(root, rel, line=None, col=None, project=None):
    path = root.joinpath(*rel.split("/"))
    lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if line is None:
        line, col = len(lines), len(lines[-1])
    args = ["complete", path, line, col]
    if project is not None:
        args += ["--project", project]
    return [c["name"] for c in run_json(args, root)["completions"]]
