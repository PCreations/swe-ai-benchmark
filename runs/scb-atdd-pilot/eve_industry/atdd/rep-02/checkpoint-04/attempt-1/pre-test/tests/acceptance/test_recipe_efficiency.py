"""Acceptance tests for recipe ME/TE flags and waste display.

`python industry.py recipe <name> --sde <dir> [-me N] [-te N] [-waste]`
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run(name, *flags):
    return subprocess.run(
        [sys.executable, ENTRY, "recipe", name, "--sde", SDE, *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def parse(stdout):
    """Return (recipe lines, header cells, rows) of the final ITEM block."""
    lines = [l.rstrip() for l in stdout.rstrip().splitlines()]
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"No ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]
    assert block[6] == "Recipe:"
    recipe = block[7:10]
    table = block[10:]
    assert len(table) >= 2, "Materials table missing"
    head = [c.strip() for c in table[0].strip().strip("|").split("|")]
    sep = table[1].strip()
    assert sep.startswith("|") and sep.endswith("|")
    assert set(sep) <= set("|:- "), f"Bad separator row {sep!r}"
    assert sep.count("|") == len(head) + 1
    rows = []
    for row in table[2:]:
        r = row.strip()
        assert r.startswith("|") and r.endswith("|"), f"Bad row {row!r}"
        cells = [c.strip() for c in r.strip("|").split("|")]
        assert len(cells) == len(head), f"Bad row {row!r}"
        rows.append(tuple(cells))
    return recipe, head, rows


def ok(name, *flags):
    res = run(name, *flags)
    assert res.returncode == 0, res.stderr
    return parse(res.stdout)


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


def naga_recipe(minutes):
    return ["Activity: Manufacturing", "Output Quantity: 1", f"Run Time: {minutes}"]


# ---------------------------------------------------------------- defaults
def test_defaults_unchanged():
    recipe, head, rows = ok("Naga")
    assert recipe == naga_recipe(250)
    assert head == ["Item", "Quantity", "Buildable"]
    assert rows == NAGA_ME0


def test_explicit_zero_flags_match_defaults():
    recipe, head, rows = ok("Naga", "--material-efficiency", "0", "--time-efficiency", "0")
    assert recipe == naga_recipe(250)
    assert head == ["Item", "Quantity", "Buildable"]
    assert rows == NAGA_ME0


# ---------------------------------------------------------------- ME
@pytest.mark.parametrize("flag", ["--material-efficiency", "-me"])
def test_naga_me10(flag):
    recipe, head, rows = ok("Naga", flag, "10")
    assert recipe == naga_recipe(250)
    assert head == ["Item", "Quantity", "Buildable"]
    assert rows == NAGA_ME10


def test_naga_me5():
    recipe, _, rows = ok("Naga", "-me", "5")
    assert recipe == naga_recipe(250)
    assert rows == NAGA_ME5


def test_me_rounds_up_and_floors_at_one():
    _, _, rows = ok("Barrage L", "-me", "10")
    assert rows == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),  # ceil(13.5)
        ("R.A.M.- Ammunition Tech", "1", "Yes"),  # max(1, 0.9)
    ]


def test_me_rounding_legion():
    _, _, rows = ok("Legion", "-me", "10")
    assert rows == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "15", "Yes"),
        ("Nanowire Composites", "19", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "14", "Yes"),
        ("Superconducting Radar Amplifier", "11", "Yes"),
    ]


def test_me_does_not_affect_reactions():
    recipe, _, rows = ok("Fernite Carbide", "-me", "10")
    assert recipe[0] == "Activity: Reactions"
    assert rows == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# ---------------------------------------------------------------- TE
@pytest.mark.parametrize("flag", ["--time-efficiency", "-te"])
def test_naga_te20(flag):
    recipe, _, rows = ok("Naga", flag, "20")
    assert recipe == naga_recipe(200)
    assert rows == NAGA_ME0


def test_naga_me10_te20():
    recipe, _, rows = ok("Naga", "-me", "10", "-te", "20")
    assert recipe == naga_recipe(200)
    assert rows == NAGA_ME10


def test_te10_barrage():
    # 14400 s * 0.9 = 12960 s = 216 min
    recipe, _, _ = ok("Barrage L", "-te", "10")
    assert recipe[2] == "Run Time: 216"


def test_te_run_time_rounds_up_minutes():
    # 75 s * 0.98 = 73.5 s -> 2 minutes; 75 s * 0.8 = 60 s -> 1 minute
    recipe, _, _ = ok("Spatial Attunement Unit", "-te", "2")
    assert recipe[2] == "Run Time: 2"
    recipe, _, _ = ok("Spatial Attunement Unit", "-te", "20")
    assert recipe[2] == "Run Time: 1"


# ---------------------------------------------------------------- waste
@pytest.mark.parametrize("flag", ["--display-waste", "-waste"])
def test_naga_me5_waste(flag):
    recipe, head, rows = ok("Naga", "-me", "5", flag)
    assert recipe == naga_recipe(250)
    assert head == ["Item", "Quantity", "Waste", "Buildable"]
    assert rows == [
        ("Isogen", "24700", "1300", "No"),
        ("Megacyte", "494", "26", "No"),
        ("Mexallon", "222300", "11700", "No"),
        ("Nocxium", "9880", "520", "No"),
        ("Pyerite", "1235000", "65000", "No"),
        ("Tritanium", "3458000", "182000", "No"),
        ("Zydrine", "2470", "130", "No"),
    ]


def test_waste_at_max_me_is_zero():
    _, head, rows = ok("Naga", "-me", "10", "-waste")
    assert head == ["Item", "Quantity", "Waste", "Buildable"]
    assert rows == [(n, q, "0", b) for n, q, b in NAGA_ME10]


def test_waste_with_default_me():
    _, head, rows = ok("Naga", "--display-waste")
    assert head == ["Item", "Quantity", "Waste", "Buildable"]
    assert [r[2] for r in rows] == ["2600", "52", "23400", "1040", "130000", "364000", "260"]


def test_waste_uses_rounded_amounts():
    _, _, rows = ok("Barrage L", "-waste")
    assert rows == [
        ("Fernite Carbide", "3000", "300", "Yes"),
        ("Fullerides", "1200", "120", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "flags",
    [
        ("-me", "11"),
        ("-me", "-1"),
        ("-me", "abc"),
        ("-te", "3"),
        ("-te", "22"),
        ("-te", "-2"),
        ("--time-efficiency", "21"),
        ("--material-efficiency", "100"),
    ],
)
def test_invalid_efficiency_rejected(flags):
    res = run("Naga", *flags)
    assert res.returncode != 0
    assert "ITEM:" not in res.stdout


@pytest.mark.parametrize("te", ["0", "2", "10", "18", "20"])
def test_valid_even_te_accepted(te):
    res = run("Naga", "-te", te)
    assert res.returncode == 0, res.stderr
