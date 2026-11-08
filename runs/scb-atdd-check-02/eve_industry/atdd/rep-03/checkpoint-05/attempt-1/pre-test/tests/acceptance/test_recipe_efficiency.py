"""Acceptance tests for the ME / TE / waste options of the `recipe` command.

`python industry.py recipe <name> --sde <dir>
    [--material-efficiency|-me N] [--time-efficiency|-te N] [--display-waste|-waste]`
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
ENTRY = ROOT / "industry.py"


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(ENTRY), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )


def run_recipe(name, *extra):
    proc = run_cli("recipe", name, "--sde", str(SDE), *extra)
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return proc.stdout


def cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def parse(stdout):
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    idx = max(i for i, l in enumerate(lines) if l.startswith("ITEM: "))
    block = lines[idx:]
    assert block[6] == "Recipe:", "\n".join(block)
    assert block[7].startswith("Activity: ")
    assert block[8].startswith("Output Quantity: ")
    assert block[9].startswith("Run Time: ")
    table = block[10:]
    for row in table:
        assert row.strip().startswith("|") and row.strip().endswith("|"), row
    header = cells(table[0])
    sep = cells(table[1])
    assert len(sep) == len(header) and all(re.fullmatch(r":?-+:?", c) for c in sep), table[1]
    rows = [tuple(cells(r)) for r in table[2:]]
    for r in rows:
        assert len(r) == len(header), r
    return {
        "item": block[0][len("ITEM: "):],
        "activity": block[7][len("Activity: "):],
        "output": block[8][len("Output Quantity: "):],
        "run_time": block[9][len("Run Time: "):],
        "header": header,
        "rows": rows,
    }


def three_col(rows):
    return [(n, q, "No") for n, q in rows]


NAGA_ME0 = [
    ("Isogen", "26000"), ("Megacyte", "520"), ("Mexallon", "234000"),
    ("Nocxium", "10400"), ("Pyerite", "1300000"), ("Tritanium", "3640000"),
    ("Zydrine", "2600"),
]
NAGA_ME10 = [
    ("Isogen", "23400"), ("Megacyte", "468"), ("Mexallon", "210600"),
    ("Nocxium", "9360"), ("Pyerite", "1170000"), ("Tritanium", "3276000"),
    ("Zydrine", "2340"),
]
NAGA_ME5 = [
    ("Isogen", "24700"), ("Megacyte", "494"), ("Mexallon", "222300"),
    ("Nocxium", "9880"), ("Pyerite", "1235000"), ("Tritanium", "3458000"),
    ("Zydrine", "2470"),
]
NAGA_WASTE_ME5 = ["1300", "26", "11700", "520", "65000", "182000", "130"]


# --- defaults unchanged ----------------------------------------------------

def test_defaults_match_explicit_zero():
    default = parse(run_recipe("Naga"))
    explicit = parse(run_recipe("Naga", "--material-efficiency", "0", "--time-efficiency", "0"))
    assert default == explicit
    assert default["header"] == ["Item", "Quantity", "Buildable"]
    assert default["run_time"] == "250"
    assert default["rows"] == three_col(NAGA_ME0)


# --- material efficiency ---------------------------------------------------

@pytest.mark.parametrize("flag", ["--material-efficiency", "-me"])
def test_naga_me10(flag):
    r = parse(run_recipe("Naga", flag, "10"))
    assert r["item"] == "Naga (4306)"
    assert r["run_time"] == "250"
    assert r["header"] == ["Item", "Quantity", "Buildable"]
    assert r["rows"] == three_col(NAGA_ME10)


def test_naga_me5():
    r = parse(run_recipe("Naga Blueprint", "-me", "5"))
    assert r["run_time"] == "250"
    assert r["rows"] == three_col(NAGA_ME5)


def test_me_rounds_up_and_never_below_one():
    # Barrage L: Morphite 15 -> 13.5 -> 14 ; R.A.M. 1 -> 0.9 -> 1
    r = parse(run_recipe("Barrage L", "-me", "10"))
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "5000"
    assert r["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_me_ceil_on_loki():
    r = parse(run_recipe("Loki", "-me", "10"))
    assert r["rows"] == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "15", "Yes"),
        ("Nanowire Composites", "19", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "14", "Yes"),
        ("Superconducting Ladar Amplifier", "11", "Yes"),
    ]


def test_me_does_not_affect_reactions():
    r = parse(run_recipe("Fernite Carbide", "-me", "10"))
    assert r["activity"] == "Reactions"
    assert r["output"] == "10000"
    assert r["run_time"] == "180"
    assert r["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# --- waste -----------------------------------------------------------------

@pytest.mark.parametrize("flag", ["--display-waste", "-waste"])
def test_naga_waste_me5(flag):
    r = parse(run_recipe("Naga", "-me", "5", flag))
    assert r["run_time"] == "250"
    assert r["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert r["rows"] == [
        (n, q, w, "No") for (n, q), w in zip(NAGA_ME5, NAGA_WASTE_ME5)
    ]


def test_waste_zero_at_max_me():
    r = parse(run_recipe("Naga", "-me", "10", "-waste"))
    assert r["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert r["rows"] == [(n, q, "0", "No") for n, q in NAGA_ME10]


def test_waste_at_default_me():
    r = parse(run_recipe("Naga", "--display-waste"))
    assert r["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert r["rows"] == [
        (n, q0, str(int(q0) - int(q10)), "No")
        for (n, q0), (_, q10) in zip(NAGA_ME0, NAGA_ME10)
    ]


def test_no_waste_column_without_flag():
    r = parse(run_recipe("Naga", "-me", "5"))
    assert r["header"] == ["Item", "Quantity", "Buildable"]
    assert "Waste" not in run_recipe("Naga", "-me", "5")


# --- time efficiency -------------------------------------------------------

@pytest.mark.parametrize("flag", ["--time-efficiency", "-te"])
def test_naga_te20(flag):
    r = parse(run_recipe("Naga", flag, "20"))
    assert r["run_time"] == "200"
    assert r["rows"] == three_col(NAGA_ME0)


def test_naga_me10_te20():
    r = parse(run_recipe("Naga", "-me", "10", "-te", "20"))
    assert r["run_time"] == "200"
    assert r["rows"] == three_col(NAGA_ME10)


def test_te_applies_at_seconds_level_then_rounds_up():
    # Naga 15000 s * 0.9 = 13500 s = 225 min
    assert parse(run_recipe("Naga", "-te", "10"))["run_time"] == "225"
    # Loki 300000 s * 0.98 = 294000 s = 4900 min
    assert parse(run_recipe("Loki", "-te", "2"))["run_time"] == "4900"
    # Plasma Thruster 150 s * 0.8 = 120 s = 2 min (vs 3 min without TE)
    assert parse(run_recipe("Plasma Thruster", "-te", "20"))["run_time"] == "2"
    # 150 s * 0.9 = 135 s -> 2.25 -> 3
    assert parse(run_recipe("Plasma Thruster", "-te", "10"))["run_time"] == "3"


# --- validation ------------------------------------------------------------

@pytest.mark.parametrize("args", [
    ["-me", "11"],
    ["-me", "-1"],
    ["--material-efficiency", "abc"],
    ["-te", "22"],
    ["-te", "-2"],
    ["-te", "3"],
    ["--time-efficiency", "19"],
])
def test_invalid_efficiency_values_rejected(args):
    proc = run_cli("recipe", "Naga", "--sde", str(SDE), *args)
    assert proc.returncode != 0, proc.stdout
    assert "ITEM:" not in proc.stdout
