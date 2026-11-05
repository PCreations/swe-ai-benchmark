"""Shared helpers for checkpoint 4 acceptance tests (signatures/references/search/names/stubs)."""
import json

import pytest

from conftest import MARK, run_sith

DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}
SIG_FIELDS = {"name", "params", "index", "description", "docstring"}
REF_FIELDS = {"module_path", "line", "column", "is_definition"}


class Proj:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def prep(self, rel, source):
        assert source.count(MARK) == 1
        before = source.split(MARK)[0]
        lines = before.split("\n")
        path = self.write(rel, source.replace(MARK, ""))
        return path, len(lines), len(lines[-1])

    def run(self, *args):
        return run_sith(*args, "--project", str(self.root), cwd=str(self.root))

    def _ok(self, res):
        assert res.returncode == 0, res.stderr
        assert res.stdout.endswith("\n")
        body = res.stdout[:-1]
        assert "\n" not in body
        data = json.loads(body)
        assert isinstance(data, dict) and len(data) == 1
        return data

    def signatures(self, source, rel="main.py"):
        path, line, col = self.prep(rel, source)
        data = self._ok(self.run("signatures", path, line, col))
        assert list(data.keys()) == ["signatures"]
        for s in data["signatures"]:
            assert set(s.keys()) == SIG_FIELDS
        return data["signatures"]

    def references(self, source, *flags, rel="main.py"):
        path, line, col = self.prep(rel, source)
        data = self._ok(self.run("references", path, line, col, *flags))
        (refs,) = data.values()
        assert isinstance(refs, list)
        for r in refs:
            assert set(r.keys()) == REF_FIELDS
        return refs

    def search(self, query):
        data = self._ok(self.run("search", query))
        (defs,) = data.values()
        assert isinstance(defs, list)
        for d in defs:
            assert set(d.keys()) == DEF_FIELDS - {"docstring"}
        return defs

    def names(self, rel, *flags):
        data = self._ok(self.run("names", self.root / rel, *flags))
        (defs,) = data.values()
        assert isinstance(defs, list)
        for d in defs:
            assert set(d.keys()) == DEF_FIELDS | {"is_definition"}
            assert d["is_definition"] is True
        return defs

    def nav(self, cmd, source, rel="main.py"):
        path, line, col = self.prep(rel, source)
        data = self._ok(self.run(cmd, path, line, col))
        assert list(data.keys()) == ["definitions"]
        return data["definitions"]

    def complete(self, source, rel="main.py"):
        path, line, col = self.prep(rel, source)
        data = self._ok(self.run("complete", path, line, col))
        return data["completions"]


@pytest.fixture
def proj(tmp_path):
    return Proj(tmp_path)
