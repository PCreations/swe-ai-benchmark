"""Acceptance tests for the ME / TE / waste options of the `recipe` command.

    python industry.py recipe <name> --sde <dir>
        [--material-efficiency/-me N] [--time-efficiency/-te N] [--display-waste/-waste]
"""
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
PROGRAM = os.path.join(ROOT, "industry.py")
FIXTURE_SDE = os.path.join(HERE, "sde_fixture")
REAL_SDE = os.path.join(ROOT, "sde")
TIMEOUT = 50


def run(*args, sde=FIXTURE_SDE):
    cmd = [sys.executable, PROGRAM, *args, "--sde", sde]
    return subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def cells(line):
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse(stdout):
    """Return (run_time, header_cells, rows) from the last recipe block."""
    lines = [ln.rstrip() for ln in stdout.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("ITEM: ")]
    assert starts, "no 'ITEM:' line in output:\n" + stdout
    block = lines[starts[-1]:]
    assert len(block) >= 12, "block too short:\n" + "\n".join(block)
    assert block[9].startswith("Run Time: "), block[9]
    run_time = block[9][len("Run Time: "):].strip()
    header = cells(block[10])
    sep = cells(block[11])
    assert len(sep) == len(header), block[11]
    assert all(re.fullmatch(r":?-+:?", c) for c in sep), block[11]
    rows = []
    for line in block[12:]:
        c = cells(line)
        assert len(c) == len(header), f"row has wrong cell count: {line!r}"
        rows.append(tuple(c))
    return run_time, header, rows


def ok(*args, sde=FIXTURE_SDE):
    r = run(*args, sde=sde)
    assert r.returncode == 0, r.stderr
    return parse(r.stdout)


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
NAGA_ME5_WASTE = [
    ("Isogen", "24700", "1300", "No"),
    ("Megacyte", "494", "26", "No"),
    ("Mexallon", "222300", "11700", "No"),
    ("Nocxium", "9880", "520", "No"),
    ("Pyerite", "1235000", "65000", "No"),
    ("Tritanium", "3458000", "182000", "No"),
    ("Zydrine", "2470", "130", "No"),
]


# --- Spec examples -----------------------------------------------------------

def test_naga_defaults_unchanged():
    assert ok("recipe", "Naga") == ("250", PLAIN, NAGA_ME0)


def test_naga_explicit_zero_me_te():
    assert ok("recipe", "Naga", "--material-efficiency", "0",
              "--time-efficiency", "0") == ("250", PLAIN, NAGA_ME0)


def test_naga_me10():
    assert ok("recipe", "Naga", "--material-efficiency", "10") == ("250", PLAIN, NAGA_ME10)


def test_naga_me10_short_flag():
    assert ok("recipe", "Naga", "-me", "10") == ("250", PLAIN, NAGA_ME10)


def test_naga_me5():
    assert ok("recipe", "Naga", "--material-efficiency", "5") == ("250", PLAIN, NAGA_ME5)


def test_naga_me5_display_waste():
    assert ok("recipe", "Naga", "--material-efficiency", "5",
              "--display-waste") == ("250", WASTE, NAGA_ME5_WASTE)


def test_naga_me5_display_waste_short_flags():
    assert ok("recipe", "Naga", "-me", "5", "-waste") == ("250", WASTE, NAGA_ME5_WASTE)


def test_naga_te20():
    assert ok("recipe", "Naga", "--time-efficiency", "20") == ("200", PLAIN, NAGA_ME0)


def test_naga_te20_short_flag():
    assert ok("recipe", "Naga", "-te", "20") == ("200", PLAIN, NAGA_ME0)


def test_naga_me10_te20():
    assert ok("recipe", "Naga", "-me", "10", "-te", "20") == ("200", PLAIN, NAGA_ME10)


def test_naga_blueprint_name_me10_te20():
    assert ok("recipe", "Naga Blueprint", "--material-efficiency", "10",
              "--time-efficiency", "20") == ("200", PLAIN, NAGA_ME10)


# --- Additional behaviour ----------------------------------------------------

def test_naga_te10():
    # 15000 s * 0.9 = 13500 s = 225 min
    assert ok("recipe", "Naga", "-te", "10") == ("225", PLAIN, NAGA_ME0)


def test_naga_display_waste_without_me_is_zero():
    rows = [(n, q, "0", b) for n, q, b in NAGA_ME0]
    assert ok("recipe", "Naga", "--display-waste") == ("250", WASTE, rows)


def test_naga_me10_display_waste():
    rows = [(n, q10, str(int(q0) - int(q10)), b)
            for (n, q0, b), (_, q10, _) in zip(NAGA_ME0, NAGA_ME10)]
    assert ok("recipe", "Naga", "-me", "10", "-waste") == ("250", WASTE, rows)


def test_rounding_up_and_minimum_of_one():
    # Barrage L: Morphite 15 * 0.9 = 13.5 -> 14; R.A.M. 1 * 0.9 -> at least 1.
    assert ok("recipe", "Barrage L", "-me", "10") == ("240", PLAIN, [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ])


def test_rounding_waste_column():
    assert ok("recipe", "Barrage L", "-me", "10", "-waste") == ("240", WASTE, [
        ("Fernite Carbide", "2700", "300", "Yes"),
        ("Fullerides", "1080", "120", "Yes"),
        ("Morphite", "14", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ])


def test_synthetic_widget_me_rounding():
    # beta 7*0.9=6.3 -> 7, Tritanium 12*0.9=10.8 -> 11
    assert ok("recipe", "Test Widget", "-me", "10") == ("2", PLAIN, [
        ("Alpha Part", "900000", "No"),
        ("beta Part", "7", "Yes"),
        ("Tritanium", "11", "No"),
    ])


def test_synthetic_widget_te_rounds_minutes_up():
    # 61 s * 0.8 = 48.8 s -> 1 minute
    run_time, header, rows = ok("recipe", "Test Widget", "-te", "20")
    assert run_time == "1"
    assert header == PLAIN


def test_te_exact_hour_item():
    # 3600 s * 0.8 = 2880 s = 48 minutes
    run_time, _, rows = ok("recipe", "Test Gizmo", "-te", "20")
    assert run_time == "48"
    assert rows == [("Alpha Part", "2", "No")]


def test_me_does_not_affect_reactions():
    assert ok("recipe", "Fernite Carbide", "-me", "10")[2] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# --- Validation --------------------------------------------------------------

@pytest.mark.parametrize("flags", [
    ["--material-efficiency", "11"],
    ["--material-efficiency", "-1"],
    ["-me", "abc"],
    ["-me", "2.5"],
    ["--time-efficiency", "5"],
    ["--time-efficiency", "22"],
    ["-te", "-2"],
    ["-te", "abc"],
])
def test_invalid_values_rejected(flags):
    r = run("recipe", "Naga", *flags)
    assert r.returncode != 0
    assert "ITEM:" not in r.stdout


# --- Optional: full SDE shipped with the task, if present ---------------------

@pytest.mark.skipif(
    not os.path.isfile(os.path.join(REAL_SDE, "invTypes.csv.bz2")),
    reason="full SDE not present",
)
def test_real_sde_naga_me10_te20():
    assert ok("recipe", "Naga", "-me", "10", "-te", "20",
              sde=REAL_SDE) == ("200", PLAIN, NAGA_ME10)
