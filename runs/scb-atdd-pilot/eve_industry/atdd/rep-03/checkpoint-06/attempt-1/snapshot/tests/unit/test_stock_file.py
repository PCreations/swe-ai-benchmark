import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from industry import parse_stock_file  # noqa: E402


class FakeSDE:
    name_to_id = {"R.A.M.- Ammunition Tech": 1, "Rifter": 2, "Hydrogen Fuel Block": 3}


def test_parse_stock_file_is_lenient(tmp_path):
    path = tmp_path / "stocks.txt"
    path.write_text(
        "R.A.M.- Ammunition Tech 100 extra 42 stuff\n"
        "\n"
        "# a comment line\n"
        "Rifter 5\tin hangar\n"
        "Rifter 1,000\n"
        "Hydrogen Fuel Block 7 # note\n"
        "Unknown Thing 3\n"
    )
    assert parse_stock_file(FakeSDE(), str(path)) == {1: 100, 2: 1005, 3: 7}
