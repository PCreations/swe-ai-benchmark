"""Order price rule: at most 4 significant digits when undercutting/overbidding."""

import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from market_tools import overbid, undercut  # noqa: E402


@pytest.mark.parametrize("price,expected", [
    (12000, 11990), (15000, 14990), (3000, 2999), (10000, 9999),
    (12345, 12340), (4.0, 3.999),
])
def test_undercut(price, expected):
    assert undercut(price) == pytest.approx(expected)


@pytest.mark.parametrize("price,expected", [
    (10500, 10510), (2000, 2001), (9999, 10000), (12345, 12350), (4.0, 4.001),
])
def test_overbid(price, expected):
    assert overbid(price) == pytest.approx(expected)
