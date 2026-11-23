"""Acceptance tests for the ME / TE / waste flags of `industry.py recipe`."""
import re

import pytest

from helpers import build_sde, parse_block, run_cli, type_row


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ok(*args, sde=None):
    kwargs = {} if sde is None else {"sde": sde}
    proc = run_cli("recipe", *args, **kwargs)
    assert proc.returncode == 0, proc.stderr
    return proc


def _recipe(*args, sde=None):
    return parse_block(_ok(*args, sde=sde).stdout)


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_waste_block(stdout):
    """Parse the recipe block when the Waste column is displayed.

    Returns (run_time, rows) where rows are (item, qty, waste, buildable).
    """
    lines = [ln.rstrip("\r") for ln in stdout.rstrip("\n").split("\n")]
    idx = max(i for i, ln in enumerate(lines) if ln.startswith("ITEM: "))
    block = lines[idx:]
    assert block[6] == "Recipe:", block
    assert block[9].startswith("Run Time: "), block
    assert _cells(block[10]) == ["Item", "Quantity", "Waste", "Buildable"], block[10]
    sep = _cells(block[11])
    assert len(sep) == 4 and all(re.fullmatch(r":?-+:?", c) for c in sep), block[11]
    rows = []
    for ln in block[12:]:
        assert ln.strip().startswith("|") and ln.strip().endswith("|"), (ln, block)
        cells = _cells(ln)
        assert len(cells) == 4, ln
        rows.append(tuple(cells))
    return block[9][len("Run Time: "):], rows


NAGA_ME0 = [
    ("Isogen", "26000", "No"),
    ("Megacyte", "520", "No"),
    ("Mexallon", "234000", "No"),
    ("Nocxium", "10400", "No"),
    ("Pyerite", "1300000", "No"),
    ("Tritanium", "3640000", "No"),
    ("Zydrine", "2600", "No"),
]
NAGA_ME10 = [
    ("Isogen", "23400", "No"),
    ("Megacyte", "468", "No"),
    ("Mexallon", "210600", "No"),
    ("Nocxium", "9360", "No"),
    ("Pyerite", "1170000", "No"),
    ("Tritanium", "3276000", "No"),
    ("Zydrine", "2340", "No"),
]
NAGA_ME5 = [
    ("Isogen", "24700", "No"),
    ("Megacyte", "494", "No"),
    ("Mexallon", "222300", "No"),
    ("Nocxium", "9880", "No"),
    ("Pyerite", "1235000", "No"),
    ("Tritanium", "3458000", "No"),
    ("Zydrine", "2470", "No"),
]


# ---------------------------------------------------------------------------
# Real SDE: examples from the specification
# ---------------------------------------------------------------------------

def test_naga_defaults_unchanged():
    b = _recipe("Naga")
    assert b["run_time"] == "250"
    assert b["rows"] == NAGA_ME0


def test_naga_explicit_zero_me_te_same_as_default():
    assert _ok("Naga", "--material-efficiency", "0", "--time-efficiency", "0").stdout \
        == _ok("Naga").stdout


def test_naga_me10():
    b = _recipe("Naga", "--material-efficiency", "10")
    assert b["run_time"] == "250"
    assert b["rows"] == NAGA_ME10
    assert b["item"] == "Naga (4306)"
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"


def test_naga_me5():
    b = _recipe("Naga", "--material-efficiency", "5")
    assert b["run_time"] == "250"
    assert b["rows"] == NAGA_ME5


def test_naga_short_me_flag():
    b = _recipe("Naga", "-me", "5")
    assert b["rows"] == NAGA_ME5


def test_naga_me5_display_waste():
    run_time, rows = parse_waste_block(
        _ok("Naga", "--material-efficiency", "5", "--display-waste").stdout)
    assert run_time == "250"
    assert rows == [
        ("Isogen", "24700", "1300", "No"),
        ("Megacyte", "494", "26", "No"),
        ("Mexallon", "222300", "11700", "No"),
        ("Nocxium", "9880", "520", "No"),
        ("Pyerite", "1235000", "65000", "No"),
        ("Tritanium", "3458000", "182000", "No"),
        ("Zydrine", "2470", "130", "No"),
    ]


def test_naga_short_waste_flag():
    long_ = _ok("Naga", "--material-efficiency", "5", "--display-waste").stdout
    short = _ok("Naga", "-me", "5", "-waste").stdout
    assert long_ == short


def test_naga_waste_at_me10_is_zero():
    _, rows = parse_waste_block(_ok("Naga", "-me", "10", "-waste").stdout)
    assert rows == [(n, q, "0", bld) for n, q, bld in NAGA_ME10]


def test_naga_waste_at_default_me():
    _, rows = parse_waste_block(_ok("Naga", "--display-waste").stdout)
    assert rows == [
        ("Isogen", "26000", "2600", "No"),
        ("Megacyte", "520", "52", "No"),
        ("Mexallon", "234000", "23400", "No"),
        ("Nocxium", "10400", "1040", "No"),
        ("Pyerite", "1300000", "130000", "No"),
        ("Tritanium", "3640000", "364000", "No"),
        ("Zydrine", "2600", "260", "No"),
    ]


def test_naga_te20():
    b = _recipe("Naga", "--time-efficiency", "20")
    assert b["run_time"] == "200"
    assert b["rows"] == NAGA_ME0


def test_naga_short_te_flag():
    b = _recipe("Naga", "-te", "20")
    assert b["run_time"] == "200"
    assert b["rows"] == NAGA_ME0


def test_naga_me10_te20():
    b = _recipe("Naga", "--material-efficiency", "10", "--time-efficiency", "20")
    assert b["run_time"] == "200"
    assert b["rows"] == NAGA_ME10


def test_naga_te10():
    b = _recipe("Naga", "-te", "10")
    assert b["run_time"] == "225"  # 15000 s * 0.9 = 13500 s


def test_barrage_me10_rounds_up_and_keeps_minimum_one():
    b = _recipe("Barrage L", "-me", "10")
    assert b["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),          # 13.5 -> 14
        ("R.A.M.- Ammunition Tech", "1", "Yes"),  # 0.9 -> 1
    ]


def test_reaction_not_affected_by_me():
    b = _recipe("Fernite Carbide", "-me", "10")
    assert b["activity"] == "Reactions"
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("args", [
    ("--material-efficiency", "11"),
    ("--material-efficiency", "-1"),
    ("-me", "abc"),
    ("--time-efficiency", "3"),
    ("--time-efficiency", "22"),
    ("--time-efficiency", "-2"),
    ("-te", "19"),
])
def test_invalid_efficiency_values_rejected(args):
    proc = run_cli("recipe", "Naga", *args)
    assert proc.returncode != 0
    assert "ITEM: " not in proc.stdout


@pytest.mark.parametrize("args", [
    ("-me", "0"), ("-me", "10"), ("-te", "0"), ("-te", "2"), ("-te", "18"),
])
def test_boundary_efficiency_values_accepted(args):
    proc = run_cli("recipe", "Naga", *args)
    assert proc.returncode == 0, proc.stderr
    assert "ITEM: Naga (4306)" in proc.stdout


# ---------------------------------------------------------------------------
# Synthetic SDE
# ---------------------------------------------------------------------------

@pytest.fixture
def sde(tmp_path):
    tables = {
        "invCategories": [
            [4, "Material", "None", 1],
            [6, "Ship", "None", 1],
            [9, "Blueprint", "None", 1],
            [17, "Commodity", "None", 1],
            [24, "Reaction", "None", 1],
        ],
        "invGroups": [
            [100, 6, "Frigate", "None", 0, 0, 0, 0, 1],
            [200, 4, "Mineral", "None", 0, 0, 0, 0, 1],
            [300, 9, "Frigate Blueprint", "None", 0, 0, 0, 0, 1],
            [310, 9, "Misc Blueprint", "None", 0, 0, 0, 0, 1],
            [320, 24, "Test Reactions", "None", 0, 0, 0, 0, 1],
            [400, 17, "Widget", "None", 0, 0, 0, 0, 1],
        ],
        "invMarketGroups": [
            [1, "None", "Root Things", "", "None", 1],
        ],
        "invTypes": [
            type_row(1000, 100, "Testship", "27289.0000000000", market=1),
            type_row(1001, 300, "Testship Blueprint", "0.0100000000"),
            type_row(2000, 200, "zeta Ore", "0.1000000000", market=1),
            type_row(2001, 200, "Alpha Mineral", "0.0100000000", market=1),
            type_row(2002, 400, "beta part", "1.0000000000", market=1),
            type_row(2003, 200, "Gamma Thing", "0.0100000000", market=1),
            type_row(2102, 310, "beta part Blueprint", "0.0100000000"),
            type_row(2103, 320, "Gamma Thing Reaction Formula", "0.0100000000"),
            type_row(3000, 400, "Plain Widget", "1.5000000000"),
            type_row(3001, 310, "Plain Widget Blueprint", "0.0100000000"),
            type_row(5000, 200, "Reacted Goo", "0.0500000000", market=1),
            type_row(5001, 320, "Reacted Goo Reaction Formula", "0.0100000000"),
        ],
        "invMetaTypes": [[1000, "None", 1]],
        "industryActivity": [
            [1001, 1, 3601],
            [2102, 1, 60],
            [2103, 11, 3600],
            [3001, 1, 6000],
            [5001, 11, 90],
        ],
        "industryActivityProducts": [
            [1001, 1, 1000, 1],
            [2102, 1, 2002, 1],
            [2103, 11, 2003, 200],
            [3001, 1, 3000, 7],
            [5001, 11, 5000, 300],
        ],
        "industryActivityMaterials": [
            [1001, 1, 2000, 10],
            [1001, 1, 2001, 20],
            [1001, 1, 2002, 3],
            [1001, 1, 2003, 40],
            [3001, 1, 2001, 1234567],
            [5001, 11, 2003, 100],
            [5001, 11, 2000, 50],
        ],
    }
    return build_sde(tmp_path / "sde", tables, {"Frigate": 2500.0})


def test_synthetic_me4_rounds_up_per_material(sde):
    b = _recipe("Testship", "-me", "4", sde=sde)
    assert b["rows"] == [
        ("Alpha Mineral", "20", "No"),   # 19.2 -> 20
        ("beta part", "3", "Yes"),       # 2.88 -> 3
        ("Gamma Thing", "39", "Yes"),    # 38.4 -> 39
        ("zeta Ore", "10", "No"),        # 9.6 -> 10
    ]


def test_synthetic_me4_waste(sde):
    _, rows = parse_waste_block(_ok("Testship", "-me", "4", "-waste", sde=sde).stdout)
    assert rows == [
        ("Alpha Mineral", "20", "2", "No"),
        ("beta part", "3", "0", "Yes"),
        ("Gamma Thing", "39", "3", "Yes"),
        ("zeta Ore", "10", "1", "No"),
    ]


def test_synthetic_me10(sde):
    b = _recipe("Testship", "-me", "10", sde=sde)
    assert b["rows"] == [
        ("Alpha Mineral", "18", "No"),
        ("beta part", "3", "Yes"),
        ("Gamma Thing", "36", "Yes"),
        ("zeta Ore", "9", "No"),
    ]


def test_synthetic_large_quantity(sde):
    assert _recipe("Plain Widget", "-me", "5", sde=sde)["rows"] == [
        ("Alpha Mineral", "1172839", "No")]
    assert _recipe("Plain Widget", "-me", "10", sde=sde)["rows"] == [
        ("Alpha Mineral", "1111111", "No")]


def test_synthetic_te_minutes_rounded_up(sde):
    # 3601 s * 0.98 = 3528.98 s -> 59 minutes
    assert _recipe("Testship", "-te", "2", sde=sde)["run_time"] == "59"
    # 6000 s * 0.9 = 5400 s -> 90 minutes
    assert _recipe("Plain Widget", "-te", "10", sde=sde)["run_time"] == "90"
    # 6000 s * 0.8 = 4800 s -> 80 minutes
    assert _recipe("Plain Widget", "-te", "20", sde=sde)["run_time"] == "80"


def test_synthetic_reaction_unaffected_by_me(sde):
    b = _recipe("Reacted Goo", "-me", "10", sde=sde)
    assert b["activity"] == "Reactions"
    assert b["output_qty"] == "300"
    assert b["rows"] == [
        ("Gamma Thing", "100", "Yes"),
        ("zeta Ore", "50", "No"),
    ]


def test_synthetic_header_unchanged_with_flags(sde):
    plain = _recipe("Testship", sde=sde)
    flagged = _recipe("Testship", "-me", "10", "-te", "20", sde=sde)
    for key in ("item", "group", "market", "tech", "volume", "activity",
                "output_qty"):
        assert plain[key] == flagged[key]
