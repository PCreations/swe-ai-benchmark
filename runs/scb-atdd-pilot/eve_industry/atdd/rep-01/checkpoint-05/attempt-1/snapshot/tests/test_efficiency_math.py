import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from industry import material_amount, run_time_minutes  # noqa: E402


def test_material_amount_exact_and_rounding():
    assert material_amount(26000, 5) == 24700
    assert material_amount(82, 5) == 78  # 77.9 -> 78
    assert material_amount(100, 10) == 90  # no float drift (0.9 * 100)


def test_material_amount_floors_at_one():
    assert material_amount(1, 10) == 1
    assert material_amount(1, 0) == 1


def test_material_amount_scales_with_runs():
    assert material_amount(15, 10, runs=3) == 41  # 40.5 -> 41


def test_run_time_minutes():
    assert run_time_minutes(15000, 0) == 250
    assert run_time_minutes(15000, 20) == 200
    assert run_time_minutes(2500, 20) == 34
