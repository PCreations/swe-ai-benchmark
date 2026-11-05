import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from industry import format_volume  # noqa: E402


def test_format_volume():
    assert format_volume(Decimal("15000.0")) == "15000.00"
    assert format_volume(Decimal("0.0250000000")) == "0.025"
    assert format_volume(Decimal("0.0100000000")) == "0.01"
    assert format_volume(Decimal("1E+1")) == "10.00"
