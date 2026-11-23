"""Acceptance tests for `recipe` with --material-efficiency / --time-efficiency / --display-waste."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SDE = Path(__file__).resolve().parent / "sde"
TIMEOUT = 50


def run(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), f"not a table line: {line!r}"
    return [c.strip() for c in s[1:-1].split("|")]


def parse_block(out):
    lines = [l.rstrip() for l in out.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{out}"
    block = lines[starts[-1]:]
    assert block[6] == "Recipe:", block
    assert block[7].startswith("Activity: ")
    assert block[9].startswith("Run Time: ")
    header = cells(block[10])
    sep = block[11].strip()
    assert sep.startswith("|") and set(sep) <= set("|:- "), sep
    rows = []
    for l in block[12:]:
        c = cells(l)
        assert len(c) == len(header), l
        rows.append(tuple(c))
    return {
        "item": block[0][len("ITEM: "):].strip(),
        "activity": block[7][len("Activity: "):].strip(),
        "time": block[9][len("Run Time: "):].strip(),
        "header": header,
        "rows": rows,
    }


def recipe(name, *extra):
    proc = run("recipe", name, "--sde", str(SDE), *extra)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return parse_block(proc.stdout)


PLAIN = ["Item", "Quantity", "Buildable"]
WASTE = ["Item", "Quantity", "Waste", "Buildable"]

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


# --- defaults ---------------------------------------------------------------

def test_explicit_zero_matches_default():
    default = recipe("Naga")
    explicit = recipe("Naga", "--material-efficiency", "0", "--time-efficiency", "0")
    assert default == explicit
    assert explicit["header"] == PLAIN
    assert explicit["rows"] == NAGA_ME0
    assert explicit["time"] == "250"


# --- material efficiency ----------------------------------------------------

def test_naga_me10():
    b = recipe("Naga", "--material-efficiency", "10")
    assert b["header"] == PLAIN
    assert b["time"] == "250"
    assert b["rows"] == NAGA_ME10


def test_naga_me5():
    b = recipe("Naga", "--material-efficiency", "5")
    assert b["time"] == "250"
    assert b["rows"] == NAGA_ME5


def test_short_me_flag():
    assert recipe("Naga", "-me", "10")["rows"] == NAGA_ME10


def test_me_rounds_up_per_material():
    b = recipe("Legion", "-me", "10")
    assert b["time"] == "5000"
    assert b["rows"] == [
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


def test_me_never_below_one():
    b = recipe("Barrage L", "-me", "10")
    assert b["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_me_does_not_apply_to_reactions():
    b = recipe("Fernite Carbide", "-me", "10")
    assert b["activity"] == "Reactions"
    assert b["header"] == PLAIN
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# --- waste ------------------------------------------------------------------

def test_naga_me5_display_waste():
    b = recipe("Naga", "--material-efficiency", "5", "--display-waste")
    assert b["header"] == WASTE
    assert b["time"] == "250"
    assert b["rows"] == [
        ("Isogen", "24700", "1300", "No"),
        ("Megacyte", "494", "26", "No"),
        ("Mexallon", "222300", "11700", "No"),
        ("Nocxium", "9880", "520", "No"),
        ("Pyerite", "1235000", "65000", "No"),
        ("Tritanium", "3458000", "182000", "No"),
        ("Zydrine", "2470", "130", "No"),
    ]


def test_short_waste_flag():
    long = recipe("Naga", "-me", "5", "--display-waste")
    short = recipe("Naga", "-me", "5", "-waste")
    assert short == long


def test_waste_zero_at_max_me():
    b = recipe("Naga", "-me", "10", "-waste")
    assert b["header"] == WASTE
    assert b["rows"] == [(n, q, "0", bld) for n, q, bld in NAGA_ME10]


def test_waste_with_default_me():
    b = recipe("Naga", "-waste")
    assert b["header"] == WASTE
    assert b["rows"] == [
        ("Isogen", "26000", "2600", "No"),
        ("Megacyte", "520", "52", "No"),
        ("Mexallon", "234000", "23400", "No"),
        ("Nocxium", "10400", "1040", "No"),
        ("Pyerite", "1300000", "130000", "No"),
        ("Tritanium", "3640000", "364000", "No"),
        ("Zydrine", "2600", "260", "No"),
    ]


def test_waste_accounts_for_rounding():
    b = recipe("Legion", "-me", "0", "-waste")
    assert b["header"] == WASTE
    assert b["rows"] == [
        ("Electromechanical Interface Nexus", "8", "0", "Yes"),
        ("Emergent Neurovisual Interface", "2", "0", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "0", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "0", "Yes"),
        ("Metallofullerene Plating", "16", "1", "Yes"),
        ("Nanowire Composites", "21", "2", "Yes"),
        ("Neurovisual Output Analyzer", "2", "0", "Yes"),
        ("R.A.M.- Starship Tech", "15", "1", "Yes"),
        ("Superconducting Radar Amplifier", "12", "1", "Yes"),
    ]


def test_waste_barrage_me5():
    b = recipe("Barrage L", "-me", "5", "-waste")
    assert b["rows"] == [
        ("Fernite Carbide", "2850", "150", "Yes"),
        ("Fullerides", "1140", "60", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


def test_waste_flag_is_last_block():
    proc = run("recipe", "Naga", "--sde", str(SDE), "-me", "5", "-waste")
    assert proc.returncode == 0, proc.stderr
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    assert lines[-1].replace(" ", "").startswith("|Zydrine|2470|130|No|")


# --- time efficiency --------------------------------------------------------

def test_naga_te20():
    b = recipe("Naga", "--time-efficiency", "20")
    assert b["time"] == "200"
    assert b["header"] == PLAIN
    assert b["rows"] == NAGA_ME0


def test_short_te_flag():
    assert recipe("Naga", "-te", "20")["time"] == "200"


def test_naga_me10_te20():
    b = recipe("Naga", "--material-efficiency", "10", "--time-efficiency", "20")
    assert b["time"] == "200"
    assert b["rows"] == NAGA_ME10


@pytest.mark.parametrize("te,expected", [("10", "4500"), ("20", "4000"), ("2", "4900")])
def test_te_legion(te, expected):
    assert recipe("Legion", "-te", te)["time"] == expected


@pytest.mark.parametrize("te,expected", [("20", "2"), ("18", "3"), ("14", "3"), ("0", "3")])
def test_te_applied_in_seconds_then_rounded_up(te, expected):
    # Plasma Thruster: 150 s; TE20 -> 120 s = 2 min; TE18 -> 123 s -> 3 min
    assert recipe("Plasma Thruster", "-te", te)["time"] == expected


def test_te_advanced_cerebral_accelerator():
    # 600 s * 0.8 = 480 s = 8 min
    assert recipe("Advanced Cerebral Accelerator", "-te", "20")["time"] == "8"


def test_all_flags_combined():
    b = recipe("Naga", "-me", "5", "-te", "10", "-waste")
    assert b["time"] == "225"
    assert b["header"] == WASTE
    assert b["rows"][0] == ("Isogen", "24700", "1300", "No")


# --- validation -------------------------------------------------------------

@pytest.mark.parametrize("flags", [
    ("-me", "11"),
    ("-me", "-1"),
    ("--material-efficiency", "abc"),
    ("-te", "21"),
    ("-te", "22"),
    ("-te", "-2"),
    ("-te", "5"),
    ("--time-efficiency", "1"),
])
def test_invalid_values_rejected(flags):
    proc = run("recipe", "Naga", "--sde", str(SDE), *flags)
    assert proc.returncode != 0
    assert "ITEM: Naga" not in proc.stdout
