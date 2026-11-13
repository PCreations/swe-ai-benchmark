"""Extra edge cases for JSON / BENCH input formats."""
import json


def _w(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return p


def test_bench_trailing_whitespace_and_inline_comment(run, tmp_path):
    p = _w(tmp_path, "c.bench", "INPUT(a)   \nOUTPUT(y) # out\ny = NOT(a)\t\n")
    r = run(["eval", p.name, "--set", "a=0"], cwd=tmp_path)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=1\n"


def test_bench_redefine_input(run, tmp_path):
    p = _w(tmp_path, "c.bench", "INPUT(a)\nOUTPUT(y)\na = NOT(a)\ny = BUF(a)\n")
    r = run(["check", p.name, "--json"], cwd=tmp_path)
    assert r.code == 3
    assert json.loads(r.out)["error"]["type"] == "RedefinitionError"


def test_format_equals_syntax(run, tmp_path):
    p = _w(tmp_path, "c.txt", "INPUT(a)\nOUTPUT(y)\ny = BUF(a)\n")
    r = run(["check", "--format=bench", p.name, "--json"], cwd=tmp_path)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out)["format"] == "bench"


def test_json_missing_file(run, tmp_path):
    r = run(["check", "nope.json", "--json"], cwd=tmp_path)
    assert r.code == 1
    assert json.loads(r.out)["error"]["type"] == "FileNotFoundError"


def test_json_bool_version_rejected(run, tmp_path):
    doc = {"format_version": True, "inputs": [], "outputs": [], "assignments": []}
    p = _w(tmp_path, "c.json", json.dumps(doc))
    r = run(["check", p.name, "--json"], cwd=tmp_path)
    assert r.code == 3
    assert json.loads(r.out)["error"]["type"] == "JsonSchemaError"
