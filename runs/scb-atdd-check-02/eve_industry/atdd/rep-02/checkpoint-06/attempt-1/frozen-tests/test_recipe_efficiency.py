"""Acceptance tests for recipe --material-efficiency / --time-efficiency / --display-waste."""
import re

import pytest

from conftest import SDE_DIR, parse_block, run_cli


def run_recipe(name, *flags):
    proc = run_cli("recipe", name, "--sde", str(SDE_DIR), *flags)
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return parse_block(proc.stdout)


NAGA_ME0 = [
    ["Isogen", "26000", "No"],
    ["Megacyte", "520", "No"],
    ["Mexallon", "234000", "No"],
    ["Nocxium", "10400", "No"],
    ["Pyerite", "1300000", "No"],
    ["Tritanium", "3640000", "No"],
    ["Zydrine", "2600", "No"],
]
NAGA_ME10 = [
    ["Isogen", "23400", "No"],
    ["Megacyte", "468", "No"],
    ["Mexallon", "210600", "No"],
    ["Nocxium", "9360", "No"],
    ["Pyerite", "1170000", "No"],
    ["Tritanium", "3276000", "No"],
    ["Zydrine", "2340", "No"],
]
NAGA_ME5 = [
    ["Isogen", "24700", "No"],
    ["Megacyte", "494", "No"],
    ["Mexallon", "222300", "No"],
    ["Nocxium", "9880", "No"],
    ["Pyerite", "1235000", "No"],
    ["Tritanium", "3458000", "No"],
    ["Zydrine", "2470", "No"],
]
NAGA_ME5_WASTE = [
    ["Isogen", "24700", "1300", "No"],
    ["Megacyte", "494", "26", "No"],
    ["Mexallon", "222300", "11700", "No"],
    ["Nocxium", "9880", "520", "No"],
    ["Pyerite", "1235000", "65000", "No"],
    ["Tritanium", "3458000", "182000", "No"],
    ["Zydrine", "2470", "130", "No"],
]


def check_plain_table(block, rows):
    assert block["table_head"] == ["Item", "Quantity", "Buildable"]
    assert len(block["table_sep"]) == 3
    assert block["rows"] == rows


# ---------------------------------------------------------------- defaults

def test_defaults_unchanged():
    block = run_recipe("Naga")
    assert block["header"]["Run Time"] == "250"
    check_plain_table(block, NAGA_ME0)


def test_explicit_zero_same_as_default():
    block = run_recipe("Naga", "--material-efficiency", "0", "--time-efficiency", "0")
    assert block["header"]["Run Time"] == "250"
    check_plain_table(block, NAGA_ME0)


# ---------------------------------------------------------------- ME

@pytest.mark.parametrize("flag", ["--material-efficiency", "-me"])
def test_naga_me10(flag):
    block = run_recipe("Naga", flag, "10")
    assert block["header"]["Run Time"] == "250"
    check_plain_table(block, NAGA_ME10)


def test_naga_me5():
    block = run_recipe("Naga", "-me", "5")
    assert block["header"]["Run Time"] == "250"
    check_plain_table(block, NAGA_ME5)


def test_naga_blueprint_me5():
    block = run_recipe("Naga Blueprint", "--material-efficiency", "5")
    check_plain_table(block, NAGA_ME5)


def test_me_rounds_up_and_floors_at_one():
    # 15 * 0.9 = 13.5 -> 14 ; 1 * 0.9 = 0.9 -> max(1, ..) -> 1
    block = run_recipe("Barrage L", "-me", "10")
    assert block["header"]["Output Quantity"] == "5000"
    check_plain_table(block, [
        ["Fernite Carbide", "2700", "Yes"],
        ["Fullerides", "1080", "Yes"],
        ["Morphite", "14", "No"],
        ["R.A.M.- Ammunition Tech", "1", "Yes"],
    ])


def test_me_tengu_rounding():
    block = run_recipe("Tengu", "-me", "10")
    check_plain_table(block, [
        ["Electromechanical Interface Nexus", "8", "Yes"],
        ["Emergent Neurovisual Interface", "2", "Yes"],
        ["Fullerene Intercalated Sheets", "8", "Yes"],
        ["Fulleroferrocene Power Conduits", "3", "Yes"],
        ["Metallofullerene Plating", "15", "Yes"],
        ["Nanowire Composites", "19", "Yes"],
        ["Neurovisual Output Analyzer", "2", "Yes"],
        ["R.A.M.- Starship Tech", "14", "Yes"],
        ["Superconducting Gravimetric Amplifier", "11", "Yes"],
    ])


def test_me_odd_value_ram():
    block = run_recipe("R.A.M.- Ammunition Tech", "-me", "7")
    check_plain_table(block, [
        ["Isogen", "77", "No"],
        ["Mexallon", "207", "No"],
        ["Nocxium", "34", "No"],
        ["Pyerite", "413", "No"],
        ["Tritanium", "518", "No"],
    ])


@pytest.mark.parametrize("query", ["Fernite Carbide", "Fernite Carbide Reaction Formula"])
def test_me_does_not_affect_reactions(query):
    block = run_recipe(query, "-me", "10")
    assert block["header"]["Activity"] == "Reactions"
    check_plain_table(block, [
        ["Ceramic Powder", "100", "Yes"],
        ["Fernite Alloy", "100", "Yes"],
        ["Hydrogen Fuel Block", "5", "Yes"],
    ])


# ---------------------------------------------------------------- waste

@pytest.mark.parametrize("flag", ["--display-waste", "-waste"])
def test_naga_me5_waste(flag):
    block = run_recipe("Naga", "-me", "5", flag)
    assert block["header"]["Run Time"] == "250"
    assert block["table_head"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert len(block["table_sep"]) == 4
    assert all(re.fullmatch(r":?-+:?", c) for c in block["table_sep"]), block["table_sep"]
    assert block["rows"] == NAGA_ME5_WASTE


def test_waste_default_me_is_full_waste_vs_me10():
    block = run_recipe("Naga", "--display-waste")
    assert block["table_head"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert block["rows"] == [
        [n, q, str(int(q) - int(q10)), b]
        for (n, q, b), (_, q10, _) in zip(NAGA_ME0, NAGA_ME10)
    ]


def test_waste_zero_at_max_me():
    block = run_recipe("Naga", "-me", "10", "-waste")
    assert block["table_head"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert block["rows"] == [[n, q, "0", b] for n, q, b in NAGA_ME10]


def test_waste_with_rounding():
    block = run_recipe("Barrage L", "-me", "5", "-waste")
    assert block["table_head"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert block["rows"] == [
        ["Fernite Carbide", "2850", "150", "Yes"],
        ["Fullerides", "1140", "60", "Yes"],
        ["Morphite", "15", "1", "No"],
        ["R.A.M.- Ammunition Tech", "1", "0", "Yes"],
    ]


def test_no_waste_column_without_flag():
    block = run_recipe("Naga", "-me", "5")
    assert "Waste" not in block["table_head"]


# ---------------------------------------------------------------- TE

@pytest.mark.parametrize("flag", ["--time-efficiency", "-te"])
def test_naga_te20(flag):
    block = run_recipe("Naga", flag, "20")
    assert block["header"]["Run Time"] == "200"
    check_plain_table(block, NAGA_ME0)


def test_naga_me10_te20():
    block = run_recipe("Naga", "-me", "10", "-te", "20")
    assert block["header"]["Run Time"] == "200"
    check_plain_table(block, NAGA_ME10)


@pytest.mark.parametrize("product,te,minutes", [
    ("Tengu", "20", "4000"),
    ("Tengu", "10", "4500"),
    ("Barrage L", "10", "216"),
    ("Barrage L", "20", "192"),
    # 2500 s * 0.98 = 2450 s = 40.83 min -> 41
    ("R.A.M.- Ammunition Tech", "2", "41"),
    # 2500 s * 0.80 = 2000 s = 33.33 min -> 34
    ("R.A.M.- Ammunition Tech", "20", "34"),
])
def test_te_run_time(product, te, minutes):
    block = run_recipe(product, "-te", te)
    assert block["header"]["Run Time"] == minutes


def test_te_and_waste_together():
    block = run_recipe("Naga", "-te", "20", "-me", "5", "-waste")
    assert block["header"]["Run Time"] == "200"
    assert block["rows"] == NAGA_ME5_WASTE


# ---------------------------------------------------------------- validation

@pytest.mark.parametrize("flags", [
    ["-me", "11"],
    ["-me", "-1"],
    ["-me", "abc"],
    ["-me", "2.5"],
    ["--material-efficiency", "100"],
    ["-te", "3"],
    ["-te", "22"],
    ["-te", "-2"],
    ["-te", "abc"],
    ["--time-efficiency", "19"],
])
def test_invalid_values_rejected(flags):
    proc = run_cli("recipe", "Naga", "--sde", str(SDE_DIR), *flags)
    assert proc.returncode != 0, proc.stdout
    assert "ITEM:" not in proc.stdout
