"""Checkpoint 5: `errors` subcommand."""
import json

from conftest import run_sith

FIELDS = {"line", "column", "until_line", "until_column", "message"}


def run_errors(tmp_path, content, name="main.py"):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return run_sith("errors", p, cwd=str(tmp_path))


def parse(res):
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert list(data.keys()) == ["errors"]
    errs = data["errors"]
    assert isinstance(errs, list)
    for e in errs:
        assert set(e.keys()) == FIELDS
        for k in ("line", "column", "until_line", "until_column"):
            assert isinstance(e[k], int) and not isinstance(e[k], bool)
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
        assert e["line"] >= 1 and e["column"] >= 0
    return errs


def test_no_errors(tmp_path):
    res = run_errors(tmp_path, "def f(a):\n    return a + 1\nprint(f(2))\n")
    assert parse(res) == []
    assert res.stdout.strip() == '{"errors":[]}' or json.loads(res.stdout) == {"errors": []}


def test_empty_file_has_no_errors(tmp_path):
    assert parse(run_errors(tmp_path, "")) == []


def test_error_on_first_line(tmp_path):
    errs = parse(run_errors(tmp_path, "def f(:\n    pass\n"))
    assert errs
    assert errs[0]["line"] == 1


def test_error_on_later_line(tmp_path):
    errs = parse(run_errors(tmp_path, "x = 1\ny = 2\nz = = 3\nw = 4\n"))
    assert errs
    assert errs[0]["line"] == 3
    assert all(e["line"] >= 3 for e in errs)


def test_error_column_points_into_line(tmp_path):
    errs = parse(run_errors(tmp_path, "x = 1\nprint(x))\n"))
    assert errs
    first = errs[0]
    assert first["line"] == 2
    assert 0 <= first["column"] <= len("print(x))")


def test_indentation_error_reported(tmp_path):
    errs = parse(run_errors(tmp_path, "def f():\nreturn 1\n"))
    assert errs
    assert errs[0]["line"] in (1, 2)


def test_errors_sorted_by_position(tmp_path):
    errs = parse(run_errors(tmp_path, "a = (\nb = 1\nc = ]\n"))
    assert errs
    positions = [(e["line"], e["column"]) for e in errs]
    assert positions == sorted(positions)


def test_missing_file_exit_1(tmp_path):
    res = run_sith("errors", tmp_path / "nope.py", cwd=str(tmp_path))
    assert res.returncode == 1
