import json

from conftest import run_sith


def test_output_is_compact_newline_terminated_json(complete):
    res = complete("alpha = 1\nalp")
    assert res.stdout.endswith("\n")
    body = res.stdout[:-1]
    assert "\n" not in body
    parsed = json.loads(body)
    assert list(parsed.keys()) == ["completions"]
    assert body == json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)


def test_completion_object_fields(complete):
    res = complete("alpha = 1\nalp")
    item = res.get("alpha")
    assert set(item.keys()) == {"name", "complete", "type", "description"}
    assert item["complete"] == "ha"


def test_zero_completions_exits_zero(complete):
    res = complete("x = 1\nqqqzzzxxxnothing")
    assert res.completions == []
    assert res.stdout == '{"completions":[]}\n'


def test_missing_file_exits_1(tmp_path):
    res = run_sith(["complete", str(tmp_path / "nope.py"), "1", "0"], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_directory_instead_of_file_exits_1(tmp_path):
    d = tmp_path / "pkg"
    d.mkdir()
    res = run_sith(["complete", str(d), "1", "0"], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_invalid_utf8_exits_1(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe\xfa'\nx\n")
    res = run_sith(["complete", str(p), "2", "1"], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_line_out_of_range_exits_1(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("x = 1\ny = 2\n", encoding="utf-8")
    res = run_sith(["complete", str(p), "50", "0"], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_column_out_of_range_exits_1(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("x = 1\nabc\n", encoding="utf-8")
    res = run_sith(["complete", str(p), "2", "4"], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_column_equal_to_line_length_is_valid(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("abcdef = 1\nabc\n", encoding="utf-8")
    res = run_sith(["complete", str(p), "2", "3"], tmp_path)
    assert res.returncode == 0, res.stderr
    assert "abcdef" in res.names


def test_syntax_error_is_tolerated(complete):
    src = "good_name = 1\ndef broken(:\n    pass\ngood_"
    res = complete(src)
    assert "good_name" in res.names


def test_syntax_error_on_cursor_line_is_tolerated(complete):
    src = "value_one = 1\nprint(value_"
    res = complete(src)
    assert "value_one" in res.names
