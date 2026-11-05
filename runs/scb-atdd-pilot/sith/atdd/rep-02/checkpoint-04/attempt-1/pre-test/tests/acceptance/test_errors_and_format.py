import json

from conftest import run_sith


def test_output_is_compact_newline_terminated_json(sith):
    res = sith.raw("value = 1\nval<|>\n")
    assert res.returncode == 0, res.stderr
    assert res.stdout.endswith("\n")
    body = res.stdout[:-1]
    assert "\n" not in body
    data = json.loads(body)
    assert body == json.dumps(data, separators=(",", ":"), ensure_ascii=False) or body == json.dumps(
        data, separators=(",", ":")
    )
    assert list(data.keys()) == ["completions"]
    for c in data["completions"]:
        assert set(c.keys()) == {"name", "complete", "type", "description"}


def test_zero_completions_exits_zero(sith):
    res = sith.raw("xqzzyvw<|>\n")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"completions": []}


def test_missing_file_exits_1(tmp_path):
    res = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert res.returncode == 1
    assert res.stderr.strip()
    assert res.stdout.strip() == ""


def test_directory_is_not_regular_file(tmp_path):
    d = tmp_path / "pkg.py"
    d.mkdir()
    res = run_sith("complete", d, 1, 0)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_invalid_utf8_exits_1(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\nx\n")
    res = run_sith("complete", p, 2, 1)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_line_out_of_range_exits_1(sith, tmp_path):
    p = sith.write("m.py", "a = 1\nb = 2\n")
    res = run_sith("complete", p, 10, 0)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_column_out_of_range_exits_1(sith):
    p = sith.write("m.py", "a = 1\nb = 2\n")
    res = run_sith("complete", p, 1, 50)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_column_at_end_of_line_is_valid(sith):
    p = sith.write("m.py", "abc = 1\nab\n")
    res = run_sith("complete", p, 2, 2)
    assert res.returncode == 0, res.stderr
    assert "abc" in [c["name"] for c in json.loads(res.stdout)["completions"]]


def test_syntax_error_is_tolerated(sith):
    src = (
        "def helper_one():\n"
        "    return 1\n"
        "\n"
        "class Broken(:\n"
        "    def x(self\n"
        "\n"
        "helper_value = 3\n"
        "help<|>\n"
    )
    res = sith.raw(src)
    assert res.returncode == 0, res.stderr
    got = [c["name"] for c in json.loads(res.stdout)["completions"]]
    assert "helper_one" in got
