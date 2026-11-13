"""Additional regression tests for checkpoint 4 edge cases."""
import json

from conftest import run_sith


def _run(tmp_path, cmd, text, *args):
    p = tmp_path / "main.py"
    p.write_text(text, encoding="utf-8")
    r = run_sith(cmd, p, *args, "--project", tmp_path, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_signature_positional_after_keyword_is_null(tmp_path):
    data = _run(tmp_path, "signatures", "def f(a, b):\n    pass\nx = f(a=1, ", 3, 11)
    assert [s["index"] for s in data["signatures"]] == [None]


def test_signature_multiline_call(tmp_path):
    data = _run(tmp_path, "signatures", "def f(a, b):\n    pass\nf(1,\n  ", 4, 2)
    assert [s["index"] for s in data["signatures"]] == [1]


def test_signature_paren_inside_string_ignored(tmp_path):
    data = _run(tmp_path, "signatures", 's = "abc("\n', 1, 9)
    assert data == {"signatures": []}


def test_references_include_plain_import(tmp_path):
    data = _run(tmp_path, "references", "import os\nos.getcwd()\n", 2, 0)
    assert [(r["line"], r["column"], r["is_definition"]) for r in data["references"]] == [
        (1, 7, True), (2, 0, False)]
