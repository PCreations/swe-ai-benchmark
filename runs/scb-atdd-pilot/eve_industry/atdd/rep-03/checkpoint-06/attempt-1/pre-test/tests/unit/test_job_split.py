import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from industry import load_simple_yaml, split_runs  # noqa: E402

TENTH = Fraction(1, 10)


def test_no_split_below_limit_or_single_run():
    assert split_runs(20, TENTH, 3) == [(20, 1)]
    assert split_runs(1, Fraction(100), 3) == [(1, 1)]


def test_split_at_exact_limit():
    assert split_runs(30, TENTH, 3) == [(15, 2)]
    assert split_runs(40, TENTH, 3) == [(20, 2)]


def test_split_uneven_within_one_run():
    assert split_runs(45, TENTH, 3) == [(23, 1), (22, 1)]
    assert split_runs(15, TENTH, Fraction(5, 4)) == [(8, 1), (7, 1)]


def test_split_capped_at_30_days():
    assert split_runs(400, TENTH, 100) == [(200, 2)]


def test_nested_yaml(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("split_days: 2.5 # comment\ncomponent_bpo_defaults:\n  me: 5\n"
                   "  te: 10\nte_bonus: 20\n")
    data = load_simple_yaml(str(cfg))
    assert data["split_days"] == 2.5
    assert data["component_bpo_defaults"] == {"me": 5, "te": 10}
    assert data["te_bonus"] == 20
