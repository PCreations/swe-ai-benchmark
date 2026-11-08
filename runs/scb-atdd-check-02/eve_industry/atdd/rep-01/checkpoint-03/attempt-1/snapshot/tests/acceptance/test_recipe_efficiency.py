"""Acceptance tests for recipe --material-efficiency / --time-efficiency / --display-waste."""
import re

import pytest

from conftest import SDE_DIR, SEP_RE, _cells, parse_block, run_cli


def run(name, *flags):
    return run_cli("recipe", name, "--sde", str(SDE_DIR), *flags)


def ok(name, *flags):
    proc = run(name, *flags)
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return proc.stdout


def recipe(name, *flags):
    return parse_block(ok(name, *flags))


def parse_waste_block(stdout):
    """Parse a block whose table has columns Item | Quantity | Waste | Buildable."""
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    idx = max(i for i, l in enumerate(lines) if l.startswith("ITEM: "))
    block = lines[idx:]
    run_time = None
    for i, line in enumerate(block):
        if line.startswith("Run Time: "):
            run_time = line[len("Run Time: "):]
            table_start = i + 1
            break
    assert run_time is not None, stdout
    assert _cells(block[table_start]) == ["Item", "Quantity", "Waste", "Buildable"], (
        block[table_start]
    )
    assert SEP_RE.match(block[table_start + 1].strip()), block[table_start + 1]
    rows = []
    for line in block[table_start + 2:]:
        cells = _cells(line)
        assert len(cells) == 4, line
        rows.append(tuple(cells))
    return {"run_time": run_time, "header": block[:table_start], "materials": rows}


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


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_defaults_unchanged():
    r = recipe("Naga")
    assert r["run_time"] == "250"
    assert r["materials"] == NAGA_ME0


def test_explicit_zero_same_as_default():
    assert ok("Naga", "--material-efficiency", "0", "--time-efficiency", "0") == ok("Naga")


@pytest.mark.parametrize("flag", ["--material-efficiency", "-me"])
def test_naga_me10(flag):
    r = recipe("Naga", flag, "10")
    assert r["run_time"] == "250"
    assert r["materials"] == NAGA_ME10
    assert r["name"] == "Naga" and r["type_id"] == 4306
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "1"


def test_naga_me5():
    r = recipe("Naga", "--material-efficiency", "5")
    assert r["run_time"] == "250"
    assert r["materials"] == NAGA_ME5


@pytest.mark.parametrize("flag", ["--display-waste", "-waste"])
def test_naga_me5_display_waste(flag):
    r = parse_waste_block(ok("Naga", "-me", "5", flag))
    assert r["run_time"] == "250"
    assert r["materials"] == NAGA_ME5_WASTE


def test_waste_block_header_lines_unchanged():
    plain = ok("Naga", "-me", "5").rstrip("\n").split("\n")
    w = parse_waste_block(ok("Naga", "-me", "5", "--display-waste"))
    idx = max(i for i, l in enumerate(plain) if l.startswith("ITEM: "))
    assert [l.rstrip() for l in plain[idx:idx + 10]] == w["header"]


@pytest.mark.parametrize("flag", ["--time-efficiency", "-te"])
def test_naga_te20(flag):
    r = recipe("Naga", flag, "20")
    assert r["run_time"] == "200"
    assert r["materials"] == NAGA_ME0


def test_naga_me10_te20():
    r = recipe("Naga", "-me", "10", "-te", "20")
    assert r["run_time"] == "200"
    assert r["materials"] == NAGA_ME10


def test_flags_before_name():
    proc = run_cli("recipe", "-me", "10", "-te", "20", "Naga", "--sde", str(SDE_DIR))
    assert proc.returncode == 0, proc.stderr
    r = parse_block(proc.stdout)
    assert r["run_time"] == "200"
    assert r["materials"] == NAGA_ME10


# ---------------------------------------------------------------------------
# Derived behaviors
# ---------------------------------------------------------------------------


def test_me_rounds_up_and_keeps_minimum_of_one():
    # Barrage L: 3000, 1200, 15, 1 per run -> ME10: 2700, 1080, ceil(13.5)=14, max(1, 0.9)=1
    r = recipe("Barrage L", "-me", "10")
    assert r["materials"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]
    assert r["output_quantity"] == "5000"


def test_waste_at_me0_relative_to_max_me():
    r = parse_waste_block(ok("Barrage L", "--display-waste"))
    assert r["materials"] == [
        ("Fernite Carbide", "3000", "300", "Yes"),
        ("Fullerides", "1200", "120", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


def test_waste_is_zero_at_me10():
    r = parse_waste_block(ok("Naga", "-me", "10", "-waste"))
    assert r["materials"] == [(n, q, "0", b) for n, q, b in NAGA_ME10]


def test_me_does_not_affect_reactions():
    base = recipe("Fernite Carbide")
    r = recipe("Fernite Carbide", "-me", "10")
    assert r["activity"] == "Reactions"
    assert r["materials"] == base["materials"]
    assert r["materials"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


def test_reaction_waste_is_zero():
    r = parse_waste_block(ok("Fernite Carbide", "-me", "5", "-waste"))
    assert r["materials"] == [
        ("Ceramic Powder", "100", "0", "Yes"),
        ("Fernite Alloy", "100", "0", "Yes"),
        ("Hydrogen Fuel Block", "5", "0", "Yes"),
    ]


def test_te_applied_to_seconds_then_rounded_up_to_minutes():
    # Plasma Thruster: 150 s. TE10 -> 135 s -> 3 min; TE20 -> 120 s -> 2 min
    assert recipe("Plasma Thruster", "-te", "10")["run_time"] == "3"
    assert recipe("Plasma Thruster", "-te", "20")["run_time"] == "2"


def test_te_on_blueprint_name():
    # Barrage L: 14400 s; TE10 -> 12960 s -> 216 min
    assert recipe("Barrage L Blueprint", "-te", "10")["run_time"] == "216"


def test_te_does_not_change_quantities_and_me_does_not_change_time():
    assert recipe("Rifter", "-te", "20")["materials"] == recipe("Rifter")["materials"]
    assert recipe("Rifter", "-me", "10")["run_time"] == "100"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["-1", "11", "100", "abc", "2.5"])
def test_invalid_material_efficiency_rejected(value):
    proc = run("Naga", f"--material-efficiency={value}")
    assert proc.returncode != 0
    assert "ITEM:" not in proc.stdout


@pytest.mark.parametrize("value", ["1", "3", "19", "-2", "22", "abc", "4.0"])
def test_invalid_time_efficiency_rejected(value):
    proc = run("Naga", f"--time-efficiency={value}")
    assert proc.returncode != 0
    assert "ITEM:" not in proc.stdout


@pytest.mark.parametrize("me", [str(i) for i in range(11)])
def test_all_valid_me_values_accepted(me):
    ceil_vals = {
        "0": "26000", "1": "25740", "2": "25480", "3": "25220", "4": "24960",
        "5": "24700", "6": "24440", "7": "24180", "8": "23920", "9": "23660",
        "10": "23400",
    }
    r = recipe("Naga", "-me", me)
    assert r["materials"][0] == ("Isogen", ceil_vals[me], "No")


@pytest.mark.parametrize("te", [str(i) for i in range(0, 21, 2)])
def test_all_valid_te_values_accepted(te):
    r = recipe("Naga", "-te", te)
    # 15000 s * (1 - te/100) is always a whole number of minutes here
    assert r["run_time"] == str(15000 * (100 - int(te)) // 6000)
