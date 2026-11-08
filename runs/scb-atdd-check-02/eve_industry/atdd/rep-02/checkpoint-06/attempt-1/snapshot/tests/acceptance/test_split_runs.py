"""Unit checks for the job-splitting rule used by `plan --build-all`."""
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from industry import split_runs  # noqa: E402

DPR = Fraction(1, 10)  # 0.1 day per run


def test_no_split_below_threshold():
    assert split_runs(20, DPR, 3) == [(20, 1)]


def test_job_reaching_threshold_is_split():
    assert split_runs(30, DPR, 3) == [(15, 2)]


def test_uneven_split_within_one_run():
    assert split_runs(45, DPR, 3) == [(23, 1), (22, 1)]
    assert split_runs(108, DPR, 3) == [(27, 4)]


def test_single_run_never_split():
    assert split_runs(1, Fraction(10), 3) == [(1, 1)]


def test_split_days_capped_at_30():
    assert split_runs(300, Fraction(1), 100) == [(28, 3), (27, 8)]
