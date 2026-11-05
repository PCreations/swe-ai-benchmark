import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from industry import split_runs  # noqa: E402

HOUR = Fraction(3600)


def test_no_split_below_threshold():
    assert split_runs(20, HOUR * Fraction(12, 5), 3) == [(20, 1)]  # 2.0 days


def test_split_at_exact_threshold():
    # 30 runs * 0.1 day = 3.0 days -> split into 2 x 15
    assert split_runs(30, HOUR * Fraction(12, 5), 3) == [(15, 2)]


def test_uneven_split_within_one_run():
    assert split_runs(45, HOUR * Fraction(12, 5), 3) == [(23, 1), (22, 1)]
    assert split_runs(460, Fraction(1152), 3) == [(154, 1), (153, 2)]


def test_single_run_never_split():
    assert split_runs(1, HOUR * 1000, 3) == [(1, 1)]


def test_split_days_capped_at_30():
    pieces = split_runs(400, HOUR * Fraction(12, 5), 100)  # 0.1 day/run, cap 30
    assert sum(r * c for r, c in pieces) == 400
    assert all(r * Fraction(1, 10) < 30 for r, _ in pieces)
