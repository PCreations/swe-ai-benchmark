"""Acceptance tests for `recipe` ME/TE/waste flags."""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
TIMEOUT = 50


def run(name, *flags):
    return subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), "recipe", name, "--sde", str(SDE), *flags],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), line
    return [c.strip() for c in s[1:-1].split("|")]


def parse(stdout, waste=False):
    lines = stdout.rstrip().splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, "no ITEM: line in output:\n" + stdout
    block = lines[starts[-1]:]
    assert len(block) >= 12, "\n".join(block)
    assert block[6].strip() == "Recipe:", block[6]
    hdr = {}
    for idx, label in [(0, "ITEM"), (7, "Activity"), (8, "Output Quantity"), (9, "Run Time")]:
        prefix = label + ": "
        assert block[idx].startswith(prefix), (idx, block[idx])
        hdr[label] = block[idx][len(prefix):].strip()
    expected = ["Item", "Quantity", "Waste", "Buildable"] if waste else ["Item", "Quantity", "Buildable"]
    assert cells(block[10]) == expected, block[10]
    sep = cells(block[11])
    assert len(sep) == len(expected), block[11]
    for c in sep:
        assert c and set(c) <= set(":-") and "-" in c, block[11]
    rows = [tuple(cells(l)) for l in block[12:]]
    for r in rows:
        assert len(r) == len(expected), r
    hdr["rows"] = rows
    return hdr


def ok(name, *flags, waste=False):
    proc = run(name, *flags)
    assert proc.returncode == 0, proc.stderr
    return parse(proc.stdout, waste=waste)


NAMES = ["Isogen", "Megacyte", "Mexallon", "Nocxium", "Pyerite", "Tritanium", "Zydrine"]
NAGA_ME0 = ["26000", "520", "234000", "10400", "1300000", "3640000", "2600"]
NAGA_ME5 = ["24700", "494", "222300", "9880", "1235000", "3458000", "2470"]
NAGA_ME10 = ["23400", "468", "210600", "9360", "1170000", "3276000", "2340"]
NAGA_WASTE_ME5 = ["1300", "26", "11700", "520", "65000", "182000", "130"]


def rows3(qtys):
    return [(n, q, "No") for n, q in zip(NAMES, qtys)]


def test_naga_defaults_unchanged():
    b = ok("Naga")
    assert b["Run Time"] == "250"
    assert b["rows"] == rows3(NAGA_ME0)


def test_naga_explicit_zero_flags():
    b = ok("Naga", "--material-efficiency", "0", "--time-efficiency", "0")
    assert b["Run Time"] == "250"
    assert b["rows"] == rows3(NAGA_ME0)


@pytest.mark.parametrize("flag", ["--material-efficiency", "-me"])
def test_naga_me10(flag):
    b = ok("Naga", flag, "10")
    assert b["ITEM"] == "Naga (4306)"
    assert b["Run Time"] == "250"
    assert b["rows"] == rows3(NAGA_ME10)


def test_naga_me5():
    b = ok("Naga", "-me", "5")
    assert b["Run Time"] == "250"
    assert b["rows"] == rows3(NAGA_ME5)


def test_naga_me5_by_blueprint_name():
    b = ok("Naga Blueprint", "-me", "5")
    assert b["rows"] == rows3(NAGA_ME5)


@pytest.mark.parametrize("flag", ["--display-waste", "-waste"])
def test_naga_me5_display_waste(flag):
    b = ok("Naga", "-me", "5", flag, waste=True)
    assert b["Run Time"] == "250"
    assert b["rows"] == [(n, q, w, "No") for n, q, w in zip(NAMES, NAGA_ME5, NAGA_WASTE_ME5)]


def test_naga_waste_default_me():
    b = ok("Naga", "--display-waste", waste=True)
    waste = [str(int(a) - int(c)) for a, c in zip(NAGA_ME0, NAGA_ME10)]
    assert b["rows"] == [(n, q, w, "No") for n, q, w in zip(NAMES, NAGA_ME0, waste)]


def test_naga_waste_at_max_me_is_zero():
    b = ok("Naga", "-me", "10", "-waste", waste=True)
    assert b["rows"] == [(n, q, "0", "No") for n, q in zip(NAMES, NAGA_ME10)]


@pytest.mark.parametrize("flag", ["--time-efficiency", "-te"])
def test_naga_te20(flag):
    b = ok("Naga", flag, "20")
    assert b["Run Time"] == "200"
    assert b["rows"] == rows3(NAGA_ME0)


def test_naga_me10_te20():
    b = ok("Naga", "-me", "10", "-te", "20")
    assert b["Run Time"] == "200"
    assert b["rows"] == rows3(NAGA_ME10)


def test_naga_te10():
    # 15000 s * 0.9 = 13500 s = 225 minutes
    b = ok("Naga", "-te", "10")
    assert b["Run Time"] == "225"


def test_plasma_thruster_te_rounding():
    # 150 s * 0.9 = 135 s -> 3 minutes; 150 s * 0.8 = 120 s -> 2 minutes
    assert ok("Plasma Thruster", "-te", "10")["Run Time"] == "3"
    assert ok("Plasma Thruster", "-te", "20")["Run Time"] == "2"


def test_plasma_thruster_me10_rounds_up_and_min_one():
    b = ok("Plasma Thruster", "-me", "10")
    assert b["rows"] == [
        ("Fernite Carbide", "12", "Yes"),  # ceil(11.7)
        ("Ferrogel", "1", "Yes"),  # max(1, 0.9)
        ("Phenolic Composites", "3", "Yes"),  # ceil(2.7)
    ]


def test_barrage_me10():
    b = ok("Barrage L", "-me", "10")
    assert b["Output Quantity"] == "5000"
    assert b["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_barrage_waste_default_me():
    b = ok("Barrage L", "-waste", waste=True)
    assert b["rows"] == [
        ("Fernite Carbide", "3000", "300", "Yes"),
        ("Fullerides", "1200", "120", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


def test_reaction_not_affected_by_me():
    b = ok("Fernite Carbide", "-me", "10")
    assert b["Activity"] == "Reactions"
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


@pytest.mark.parametrize("flags", [
    ("-me", "11"),
    ("-me", "-1"),
    ("--material-efficiency", "100"),
    ("-te", "5"),
    ("-te", "22"),
    ("-te", "-2"),
    ("--time-efficiency", "19"),
    ("-me", "abc"),
])
def test_invalid_values_rejected(flags):
    proc = run("Naga", *flags)
    assert proc.returncode != 0
    assert not any(l.startswith("ITEM: ") for l in proc.stdout.splitlines())


def test_deterministic():
    a = run("Naga", "-me", "5", "-te", "20", "-waste")
    b = run("Naga", "-me", "5", "-te", "20", "-waste")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout
