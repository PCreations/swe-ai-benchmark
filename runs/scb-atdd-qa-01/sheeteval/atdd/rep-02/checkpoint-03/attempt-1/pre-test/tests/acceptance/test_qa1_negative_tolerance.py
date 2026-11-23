"""QA round 1: negative tolerance must emit a warning mentioning
'negative tolerance' and be treated as exact match (tolerance ignored)."""
from conftest import run_cli
from test_checkpoint2 import ann, make_case, score_line


def test_negative_tolerance_warning_mentions_negative_tolerance(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10, "B3": 10}, {"B2": 10.25, "B3": 10},
        {"B2": ann(points=2, tolerance=-1), "B3": ann(points=3, tolerance=-1)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("3", "5")
    assert "negative tolerance" in res.stderr.lower(), res.stderr


def test_negative_tolerance_float_warning(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10}, {"B2": 10}, {"B2": ann(points=4, tolerance=-0.5)}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")
    assert "negative tolerance" in res.stderr.lower(), res.stderr
