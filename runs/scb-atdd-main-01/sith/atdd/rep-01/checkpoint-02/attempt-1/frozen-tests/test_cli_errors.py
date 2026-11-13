import json

from conftest import run_sith


def test_missing_file_exits_1(tmp_path):
    r = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_directory_is_not_regular_file(tmp_path):
    r = run_sith("complete", tmp_path, 1, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_invalid_utf8_exits_1(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\n")
    r = run_sith("complete", p, 1, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_line_out_of_range(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("x = 1\ny = 2\n")
    r = run_sith("complete", p, 10, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_column_out_of_range(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("x = 1\ny = 2\n")
    r = run_sith("complete", p, 1, 6)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_column_at_end_of_line_is_valid(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("x = 1\ny = 2\n")
    r = run_sith("complete", p, 1, 5)
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_zero_completions_still_exit_0(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("zqxjzqxj")
    r = run_sith("complete", p, 1, 8)
    assert r.returncode == 0, r.stderr
    assert r.stdout == b'{"completions":[]}\n'
