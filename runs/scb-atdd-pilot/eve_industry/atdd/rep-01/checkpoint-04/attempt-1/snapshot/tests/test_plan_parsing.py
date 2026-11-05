import os
from fractions import Fraction

import pytest

import industry

SDE_DIR = os.path.join(os.path.dirname(__file__), "acceptance", "sde")


@pytest.fixture(scope="module")
def sde():
    return industry.SDE(SDE_DIR)


@pytest.mark.parametrize("text,expected", [
    ("Naga", dict(name="Naga", runs=1, count=1, me=0, te=0, invention=False)),
    ("Naga 2", dict(name="Naga", runs=2, count=1, invention=False)),
    ("Barrage L 10 x10", dict(name="Barrage L", runs=10, count=10, me=0, te=0)),
    ("Barrage L 10 10 20 x3", dict(name="Barrage L", runs=10, me=10, te=20, count=3)),
    ("Barrage L 11 Accelerant Decryptor", dict(name="Barrage L", runs=11, invention=True,
                                                relic=None, count=1)),
    ("Proteus 20 None Intact Hull Section x2", dict(name="Proteus", runs=20, invention=True,
                                                    relic="Intact Hull Section", count=2)),
])
def test_parse_build_string(sde, text, expected):
    build = industry.parse_build_string(sde, text)
    for key, value in expected.items():
        assert build[key] == value, key


def test_format_helpers():
    assert industry.format_buy_volume(24, "0.1") == "2.4"
    assert industry.format_buy_volume(294000, "0.01") == "2940.0"
    assert industry.format_days(Fraction(110592)) == "1.28"
