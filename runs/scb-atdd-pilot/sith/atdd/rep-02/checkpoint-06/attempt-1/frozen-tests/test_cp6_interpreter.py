"""Checkpoint 6: interpreter mode (--interpreter / --namespaces)."""
import json

import pytest

from conftest import MARK, names, run_sith


class Interp:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def ns(self, namespaces, rel="ns.json"):
        return self.write(rel, json.dumps(namespaces))

    def run(self, cmd, source, *flags, rel="main.py"):
        assert source.count(MARK) == 1
        before = source.split(MARK)[0]
        lines = before.split("\n")
        path = self.write(rel, source.replace(MARK, ""))
        return run_sith(cmd, path, len(lines), len(lines[-1]), *flags, cwd=str(self.root))

    def ok(self, cmd, source, *flags, key):
        res = self.run(cmd, source, *flags)
        assert res.returncode == 0, res.stdout + res.stderr
        data = json.loads(res.stdout)
        assert list(data.keys()) == [key]
        return data[key]


@pytest.fixture
def it(tmp_path):
    return Interp(tmp_path)


def entry(items, name):
    m = [c for c in items if c["name"] == name]
    assert m, f"{name!r} not in {[c['name'] for c in items]}"
    return m[0]


# ----------------------------------------------------------------- completion


def test_complete_runtime_name(it):
    ns = it.ns([{"zzvar": {"type": "int", "value": "42"}}])
    comps = it.ok("complete", "zz<|>\n", "--interpreter", "--namespaces", ns, key="completions")
    c = entry(comps, "zzvar")
    assert c["type"] == "int"
    assert c["description"] == "int (runtime)"
    assert c["complete"] == "var"


def test_complete_merges_static_and_runtime(it):
    ns = it.ns([{"zzruntime": {"type": "str"}}])
    comps = it.ok(
        "complete", "zzstatic = 1\nzz<|>\n", "--interpreter", "--namespaces", ns, key="completions"
    )
    assert "zzstatic" in names(comps)
    assert "zzruntime" in names(comps)
    assert entry(comps, "zzruntime")["description"] == "str (runtime)"


def test_complete_static_has_priority(it):
    ns = it.ns([{"zzval": {"type": "str"}}])
    comps = it.ok(
        "complete", "zzval = 1\nzz<|>\n", "--interpreter", "--namespaces", ns, key="completions"
    )
    assert names(comps).count("zzval") == 1
    c = entry(comps, "zzval")
    assert c["description"] != "str (runtime)"
    assert c["type"] == "instance"


def test_complete_first_namespace_wins(it):
    ns = it.ns([{"zzdup": {"type": "int"}}, {"zzdup": {"type": "str"}, "zzother": {"type": "list"}}])
    comps = it.ok("complete", "zz<|>\n", "--interpreter", "--namespaces", ns, key="completions")
    assert names(comps).count("zzdup") == 1
    assert entry(comps, "zzdup")["type"] == "int"
    assert entry(comps, "zzdup")["description"] == "int (runtime)"
    assert entry(comps, "zzother")["description"] == "list (runtime)"


def test_complete_runtime_function_type(it):
    ns = it.ns([{"zzfn": {"type": "function", "name": "real_fn", "module": "mymod"}}])
    comps = it.ok("complete", "zz<|>\n", "--interpreter", "--namespaces", ns, key="completions")
    c = entry(comps, "zzfn")
    assert c["type"] == "function"
    assert c["description"] == "function (runtime)"


def test_no_runtime_names_without_interpreter(it):
    comps = it.ok("complete", "zz<|>\n", key="completions")
    assert "zzvar" not in names(comps)


# ----------------------------------------------------------------- infer / goto


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_nav_runtime_fallback(it, cmd):
    ns = it.ns([{"zzvar": {"type": "int", "value": "42"}}])
    defs = it.ok(cmd, "<|>zzvar\n", "--interpreter", "--namespaces", ns, key="definitions")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "zzvar"
    assert d["type"] == "int"
    assert d["description"] == "int (runtime)"


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_nav_runtime_first_match_wins(it, cmd):
    ns = it.ns([{"other": {"type": "list"}}, {"zzvar": {"type": "dict"}}, {"zzvar": {"type": "str"}}])
    defs = it.ok(cmd, "<|>zzvar\n", "--interpreter", "--namespaces", ns, key="definitions")
    assert len(defs) == 1
    assert defs[0]["type"] == "dict"
    assert defs[0]["description"] == "dict (runtime)"


def test_infer_static_has_priority(it):
    ns = it.ns([{"zzvar": {"type": "str"}}])
    src = "class Foo:\n    pass\nzzvar = Foo()\n<|>zzvar\n"
    defs = it.ok("infer", src, "--interpreter", "--namespaces", ns, key="definitions")
    assert len(defs) == 1
    assert defs[0]["name"] == "Foo"
    assert defs[0]["type"] == "instance"
    assert defs[0]["description"] != "str (runtime)"


def test_goto_static_has_priority(it):
    ns = it.ns([{"zzvar": {"type": "str"}}])
    src = "zzvar = 1\n<|>zzvar\n"
    defs = it.ok("goto", src, "--interpreter", "--namespaces", ns, key="definitions")
    assert len(defs) == 1
    assert defs[0]["line"] == 1
    assert defs[0]["description"] != "str (runtime)"


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_nav_unknown_without_interpreter_is_empty(it, cmd):
    assert it.ok(cmd, "<|>zzvar\n", key="definitions") == []


# ----------------------------------------------------------------- flag rules


SRC = "import os\ndef func(a, b):\n    return a\nzzz = 1\nfunc(<|>zzz)\n"


@pytest.mark.parametrize(
    "cmd,key",
    [("complete", "completions"), ("infer", "definitions"), ("goto", "definitions"),
     ("signatures", "signatures")],
)
def test_interpreter_without_namespaces_identical(it, cmd, key):
    normal = it.run(cmd, SRC)
    interp = it.run(cmd, SRC, "--interpreter")
    assert normal.returncode == 0, normal.stderr
    assert interp.returncode == 0, interp.stderr
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_fails(it, cmd):
    ns = it.ns([{"zzvar": {"type": "int"}}])
    res = it.run(cmd, SRC, "--namespaces", ns)
    assert res.returncode == 1
    assert (res.stdout + res.stderr).strip()


def test_signatures_accept_interpreter_with_namespaces(it):
    ns = it.ns([{"zzvar": {"type": "int"}}])
    sigs = it.ok("signatures", SRC, "--interpreter", "--namespaces", ns, key="signatures")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "func"
    assert sigs[0]["index"] == 0
