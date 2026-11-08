"""Shared helpers for checkpoint 4 acceptance tests (no tests here)."""
import json

from conftest import run_sith

DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
              "description"}


def make_project(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def pos(src, needle, occurrence=-1, offset=0):
    idxs, start = [], 0
    while True:
        i = src.find(needle, start)
        if i < 0:
            break
        idxs.append(i)
        start = i + 1
    assert idxs, needle
    i = idxs[occurrence] + offset
    before = src[:i]
    return before.count("\n") + 1, i - (before.rfind("\n") + 1)


def run_json(*args):
    r = run_sith(*args)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    data = json.loads(body)
    assert body == json.dumps(data, separators=(",", ":"))
    assert isinstance(data, dict)
    return data


def single_list(data):
    """Return the list held by the single top-level key of the output."""
    assert len(data) == 1, data
    (value,) = data.values()
    assert isinstance(value, list)
    return value


def signatures(root, rel, needle, occurrence=-1, offset=0, project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    args = ["signatures", path, line, col]
    if project is not None:
        args += ["--project", project]
    data = run_json(*args)
    assert list(data.keys()) == ["signatures"]
    for s in data["signatures"]:
        assert {"name", "params", "index", "description", "docstring"} <= set(s)
    return data["signatures"]


def references(root, rel, needle, occurrence=-1, offset=0, scope=None,
               project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    args = ["references", path, line, col]
    if scope is not None:
        args += ["--scope", scope]
    if project is not None:
        args += ["--project", project]
    refs = single_list(run_json(*args))
    for r in refs:
        assert {"module_path", "line", "column", "is_definition"} <= set(r)
        assert isinstance(r["is_definition"], bool)
    return [(r["module_path"], r["line"], r["column"], r["is_definition"])
            for r in refs]


def search(query, project):
    res = single_list(run_json("search", query, "--project", project))
    for d in res:
        assert DEF_FIELDS <= set(d)
        assert "docstring" not in d
    return res


def names_cmd(path, all_scopes=False, project=None):
    args = ["names", path]
    if all_scopes:
        args.append("--all-scopes")
    if project is not None:
        args += ["--project", project]
    res = single_list(run_json(*args))
    for d in res:
        assert DEF_FIELDS <= set(d)
        assert d["is_definition"] is True
    return res


def defs(cmd, root, rel, needle, occurrence=-1, offset=0, project=None,
         follow=False):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    args = [cmd, path, line, col]
    if follow:
        args.append("--follow-imports")
    if project is not None:
        args += ["--project", project]
    data = run_json(*args)
    assert list(data.keys()) == ["definitions"]
    return data["definitions"]


def complete_end(root, rel, project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    lines = src.split("\n")
    args = ["complete", path, len(lines), len(lines[-1])]
    if project is not None:
        args += ["--project", project]
    return run_json(*args)["completions"]
