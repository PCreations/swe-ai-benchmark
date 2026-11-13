import json

from conftest import assert_error


AGG = "aggregate count(*) as n\n"


def test_dsl_from_stdin(run_mtl):
    res = run_mtl("filter(location == 'Paris')\n" + AGG, stdin_dsl=True)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}


def test_out_file(run_mtl, tmp_path):
    out = tmp_path / "result.json"
    res = run_mtl(AGG, args=["--out", str(out)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == {"n": 5}
    assert res.stdout.strip() == ""


def test_missing_csv_is_bad_io(run_mtl, tmp_path):
    res = run_mtl(AGG, raw_csv_path=tmp_path / "nope.csv")
    assert_error(res, 3, "bad_io")


def test_missing_dsl_is_bad_io(run_mtl, tmp_path):
    res = run_mtl(AGG, raw_dsl_path=tmp_path / "nope.mtl")
    assert_error(res, 3, "bad_io")


def test_missing_aggregate_is_bad_dsl(run_mtl):
    res = run_mtl("filter(price > 1)\n")
    assert_error(res, 1, "bad_dsl")


def test_two_aggregates_is_bad_dsl(run_mtl):
    res = run_mtl(AGG + "aggregate sum(price) as s\n")
    assert_error(res, 1, "bad_dsl")


def test_two_group_by_is_bad_dsl(run_mtl):
    res = run_mtl("group_by(location)\ngroup_by(item)\n" + AGG)
    assert_error(res, 1, "bad_dsl")


def test_two_windows_is_bad_dsl(run_mtl):
    res = run_mtl("window(1h)\nwindow(1d)\n" + AGG)
    assert_error(res, 1, "bad_dsl")


def test_malformed_expression_is_bad_dsl(run_mtl):
    res = run_mtl("filter(price >)\n" + AGG)
    assert_error(res, 1, "bad_dsl")


def test_unknown_statement_is_bad_dsl(run_mtl):
    res = run_mtl("select(price)\n" + AGG)
    assert_error(res, 1, "bad_dsl")


def test_missing_alias_is_bad_dsl(run_mtl):
    res = run_mtl("aggregate sum(price)\n")
    assert_error(res, 1, "bad_dsl")


def test_duplicate_alias_is_bad_dsl(run_mtl):
    res = run_mtl("aggregate sum(price) as x, count(*) as x\n")
    assert_error(res, 1, "bad_dsl")


def test_bad_window_unit_is_bad_dsl(run_mtl):
    res = run_mtl("window(5s)\n" + AGG)
    assert_error(res, 1, "bad_dsl")


def test_unknown_aggregate_function_is_bad_dsl(run_mtl):
    res = run_mtl("aggregate mode(price) as m\n")
    assert_error(res, 1, "bad_dsl")


def test_unterminated_string_is_bad_dsl(run_mtl):
    res = run_mtl("filter(location == 'Paris)\n" + AGG)
    assert_error(res, 1, "bad_dsl")
