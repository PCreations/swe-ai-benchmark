"""Acceptance tests for the `errors` subcommand (checkpoint 5)."""
import json

from conftest import run_sith

FIELDS = {"line", "column", "until_line", "until_column", "message"}


def run_errors(path):
    r = run_sith("errors", path)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    data = json.loads(r.stdout)
    assert list(data.keys()) == ["errors"]
    errs = data["errors"]
    assert isinstance(errs, list)
    for e in errs:
        assert FIELDS <= set(e)
        for k in ("line", "column", "until_line", "until_column"):
            assert isinstance(e[k], int) and not isinstance(e[k], bool)
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    return errs


def test_errors_clean_file(tmp_path):
    p = tmp_path / "ok.py"
    p.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    r = run_sith("errors", p)
    assert r.returncode == 0
    assert r.stdout == '{"errors":[]}\n'


def test_errors_empty_file(tmp_path):
    p = tmp_path / "empty.py"
    p.write_text("", encoding="utf-8")
    assert run_errors(p) == []


def test_errors_reports_syntax_error_position(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("x = 1\ny = 2\nz = = 3\nw = 4\n", encoding="utf-8")
    errs = run_errors(p)
    assert len(errs) >= 1
    assert errs[0]["line"] == 3
    assert all(e["line"] == 3 for e in errs)


def test_errors_bad_def(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("def f(:\n    pass\n", encoding="utf-8")
    errs = run_errors(p)
    assert len(errs) >= 1
    assert errs[0]["line"] == 1


def test_errors_one_based_line_zero_based_column(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("a = 1\nb = (1 +)\n", encoding="utf-8")
    errs = run_errors(p)
    assert len(errs) >= 1
    e = errs[0]
    assert e["line"] == 2
    # error lies within line 2 ("b = (1 +)" has 9 characters)
    assert 0 <= e["column"] <= 9


def test_errors_sorted_by_position(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("x = = 1\n\ndef ok():\n    return 1\n\ny = )\n",
                 encoding="utf-8")
    errs = run_errors(p)
    assert len(errs) >= 1
    assert errs[0]["line"] == 1
    keys = [(e["line"], e["column"]) for e in errs]
    assert keys == sorted(keys)


def test_errors_deterministic(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("if True\n    pass\n", encoding="utf-8")
    first = run_sith("errors", p)
    second = run_sith("errors", p)
    assert first.returncode == 0
    assert first.stdout == second.stdout
    errs = json.loads(first.stdout)["errors"]
    assert errs and errs[0]["line"] == 1


def test_errors_missing_file(tmp_path):
    r = run_sith("errors", tmp_path / "nope.py")
    assert r.returncode == 1
    assert r.stdout == ""
