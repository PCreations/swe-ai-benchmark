from fractions import Fraction

from industry import split_runs


def test_no_split_below_threshold():
    assert split_runs(20, Fraction(1, 10), 3) == [(20, 1)]


def test_single_run_never_split():
    assert split_runs(1, Fraction(10), 3) == [(1, 1)]


def test_exact_threshold_is_split():
    assert split_runs(30, Fraction(1, 10), 3) == [(15, 2)]


def test_uneven_split_within_one_run():
    assert split_runs(460, Fraction(1152, 86400), 3) == [(154, 1), (153, 2)]
    assert split_runs(45, Fraction(1, 10), 3) == [(23, 1), (22, 1)]


def test_split_days_capped_at_30():
    assert split_runs(400, Fraction(1, 10), 30) == split_runs(400, Fraction(1, 10), 100)
