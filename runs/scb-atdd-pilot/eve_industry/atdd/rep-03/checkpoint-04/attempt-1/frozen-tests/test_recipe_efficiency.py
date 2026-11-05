"""Acceptance tests for the recipe ME/TE/waste flags.

`python industry.py recipe <name> --sde <dir>
    [--material-efficiency/-me N] [--time-efficiency/-te N] [--display-waste/-waste]`
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run(*args, sde=SDE):
    return subprocess.run(
        [sys.executable, ENTRY, *args, "--sde", sde],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
    )


def split_row(line):
    line = line.strip()
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse_block(stdout):
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]
    assert block[6] == "Recipe:"
    assert block[7].startswith("Activity: ")
    assert block[9].startswith("Run Time: ")
    header = split_row(block[10])
    sep = split_row(block[11])
    assert len(sep) == len(header)
    for cell in sep:
        assert cell and set(cell) <= set(":-") and "-" in cell, block[11]
    rows = [tuple(split_row(l)) for l in block[12:]]
    for r in rows:
        assert len(r) == len(header), r
    return {
        "item": block[0][len("ITEM: "):],
        "activity": block[7][len("Activity: "):],
        "output_qty": block[8][len("Output Quantity: "):],
        "run_time": block[9][len("Run Time: "):],
        "header": header,
        "rows": rows,
    }


def recipe(name, *flags):
    res = run("recipe", name, *flags)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_block(res.stdout)


NAMES = ["Isogen", "Megacyte", "Mexallon", "Nocxium", "Pyerite", "Tritanium", "Zydrine"]
NAGA_ME0 = ["26000", "520", "234000", "10400", "1300000", "3640000", "2600"]
NAGA_ME5 = ["24700", "494", "222300", "9880", "1235000", "3458000", "2470"]
NAGA_ME10 = ["23400", "468", "210600", "9360", "1170000", "3276000", "2340"]
NAGA_WASTE_ME5 = ["1300", "26", "11700", "520", "65000", "182000", "130"]


def rows3(qtys, buildable=None):
    buildable = buildable or ["No"] * len(qtys)
    return [(n, q, b) for n, q, b in zip(NAMES, qtys, buildable)]


# ------------------------------------------------------------- spec examples

def test_defaults_unchanged():
    b = recipe("Naga")
    assert b["header"] == ["Item", "Quantity", "Buildable"]
    assert b["run_time"] == "250"
    assert b["rows"] == rows3(NAGA_ME0)


def test_explicit_zero_same_as_default():
    assert recipe("Naga", "--material-efficiency", "0", "--time-efficiency", "0") == recipe("Naga")


def test_naga_me10():
    b = recipe("Naga", "--material-efficiency", "10")
    assert b["header"] == ["Item", "Quantity", "Buildable"]
    assert b["run_time"] == "250"
    assert b["rows"] == rows3(NAGA_ME10)


def test_naga_me5():
    b = recipe("Naga", "--material-efficiency", "5")
    assert b["run_time"] == "250"
    assert b["rows"] == rows3(NAGA_ME5)


def test_naga_me5_display_waste():
    b = recipe("Naga", "--material-efficiency", "5", "--display-waste")
    assert b["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert b["run_time"] == "250"
    assert b["rows"] == [
        (n, q, w, "No") for n, q, w in zip(NAMES, NAGA_ME5, NAGA_WASTE_ME5)
    ]


def test_naga_te20():
    b = recipe("Naga", "--time-efficiency", "20")
    assert b["run_time"] == "200"
    assert b["rows"] == rows3(NAGA_ME0)


def test_naga_me10_te20():
    b = recipe("Naga", "--material-efficiency", "10", "--time-efficiency", "20")
    assert b["run_time"] == "200"
    assert b["rows"] == rows3(NAGA_ME10)


# ------------------------------------------------------------- short flags

def test_short_flags_equal_long_flags():
    long_ = recipe("Naga", "--material-efficiency", "5", "--time-efficiency", "20",
                   "--display-waste")
    short = recipe("Naga", "-me", "5", "-te", "20", "-waste")
    assert short == long_
    assert short["run_time"] == "200"
    assert short["header"] == ["Item", "Quantity", "Waste", "Buildable"]


# ------------------------------------------------------------- ME rules

def test_me_rounds_up_and_never_below_one():
    # 15*0.9=13.5 -> 14 ; 1*0.9 -> 1 ; 3000*0.9 = 2700
    b = recipe("Barrage L", "-me", "10")
    assert b["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_me3_rounding():
    # 520*0.97 = 504.4 -> 505
    b = recipe("Naga", "-me", "3")
    assert b["rows"] == rows3(["25220", "505", "226980", "10088", "1261000", "3530800", "2522"])


def test_tengu_me10():
    b = recipe("Tengu", "-me", "10")
    assert b["run_time"] == "5000"
    assert b["rows"] == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "15", "Yes"),
        ("Nanowire Composites", "19", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "14", "Yes"),
        ("Superconducting Gravimetric Amplifier", "11", "Yes"),
    ]


def test_me_does_not_affect_reactions():
    b = recipe("Fernite Carbide", "-me", "10")
    assert b["activity"] == "Reactions"
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# ------------------------------------------------------------- waste

def test_waste_at_me0_is_difference_to_max_me():
    b = recipe("Barrage L", "-waste")
    assert b["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert b["rows"] == [
        ("Fernite Carbide", "3000", "300", "Yes"),
        ("Fullerides", "1200", "120", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


def test_waste_at_me10_is_zero():
    b = recipe("Naga", "-me", "10", "-waste")
    assert b["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert b["rows"] == [(n, q, "0", "No") for n, q in zip(NAMES, NAGA_ME10)]


def test_no_waste_column_without_flag():
    b = recipe("Naga", "-me", "5")
    assert "Waste" not in b["header"]


# ------------------------------------------------------------- TE rules

@pytest.mark.parametrize(
    "name,te,expected",
    [
        ("Naga", "2", "245"),
        ("Naga", "10", "225"),
        ("Barrage L", "2", "236"),     # 14112s -> 235.2 -> 236
        ("Barrage L", "10", "216"),
        ("Barrage L", "20", "192"),
        ("Plasma Thruster", "10", "3"),  # 135s -> 2.25 -> 3
        ("Plasma Thruster", "20", "2"),  # 120s -> 2
        ("Advanced Cerebral Accelerator", "10", "9"),
    ],
)
def test_te_reduces_run_time(name, te, expected):
    b = recipe(name, "-te", te)
    assert b["run_time"] == expected


def test_te_does_not_change_quantities():
    assert recipe("Barrage L", "-te", "20")["rows"] == recipe("Barrage L")["rows"]


# ------------------------------------------------------------- validation

@pytest.mark.parametrize(
    "flags",
    [
        ["-me", "11"],
        ["-me", "-1"],
        ["-me", "abc"],
        ["-me", "2.5"],
        ["--material-efficiency", "100"],
        ["-te", "21"],
        ["-te", "22"],
        ["-te", "-2"],
        ["-te", "5"],
        ["-te", "1"],
        ["--time-efficiency", "19"],
        ["-te", "x"],
    ],
)
def test_invalid_values_rejected(flags):
    res = run("recipe", "Naga", *flags)
    assert res.returncode != 0
    assert "ITEM: Naga (4306)" not in res.stdout


@pytest.mark.parametrize("me", [str(i) for i in range(11)])
def test_all_valid_me_values_accepted(me):
    assert recipe("Naga", "-me", me)["item"] == "Naga (4306)"


@pytest.mark.parametrize("te", [str(i) for i in range(0, 21, 2)])
def test_all_valid_te_values_accepted(te):
    assert recipe("Naga", "-te", te)["item"] == "Naga (4306)"
