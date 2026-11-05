import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest  # noqa: E402

from industry import parse_stock_file, plan_material_amount, stacked_me  # noqa: E402


class FakeSDE:
    name_to_id = {"Morphite": 11399, "Datacore - Nuclear Physics": 20424,
                  "Hydrogen Fuel Block": 4246}


def test_parse_stock_file_lenient(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("Morphite 470 spare\n\nDatacore - Nuclear Physics 30\tin hangar\n"
                 "# comment\nMorphite 30\nHydrogen Fuel Block 1,000\n")
    assert parse_stock_file(str(p), FakeSDE()) == {11399: 500, 20424: 30, 4246: 1000}


def test_parse_stock_file_unknown_item(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("Nonexistent Thing 5\n")
    with pytest.raises(ValueError):
        parse_stock_file(str(p), FakeSDE())


def test_stacked_me():
    assert stacked_me(0, 10) == 10
    assert stacked_me(10, 10) == 19
    assert plan_material_amount(32000, stacked_me(10, 10), 10) == 259200
    assert stacked_me(10, 10) == Fraction(19)
