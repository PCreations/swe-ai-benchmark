import argparse
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import industry  # noqa: E402


def test_me_quantity_exact_rounding():
    assert industry.me_quantity(520, 3) == 505  # 504.4 -> 505
    assert industry.me_quantity(100, 3) == 97  # no float drift upwards
    assert industry.me_quantity(1, 10) == 1
    assert industry.me_quantity(15, 10) == 14
    assert industry.me_quantity(10, 10, runs=3) == 27


def test_te_seconds():
    assert industry.te_seconds(15000, 20) == 12000
    assert industry.te_seconds(150, 10) == 135


@pytest.mark.parametrize("value", ["-1", "11", "2.5", "x"])
def test_material_efficiency_rejects(value):
    with pytest.raises(argparse.ArgumentTypeError):
        industry.material_efficiency(value)


@pytest.mark.parametrize("value", ["-2", "22", "3", "x"])
def test_time_efficiency_rejects(value):
    with pytest.raises(argparse.ArgumentTypeError):
        industry.time_efficiency(value)
