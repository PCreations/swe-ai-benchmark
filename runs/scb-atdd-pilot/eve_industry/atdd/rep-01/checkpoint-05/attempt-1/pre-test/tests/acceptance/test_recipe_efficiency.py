"""Acceptance tests for the recipe ME/TE/waste flags:

`python industry.py recipe <name> --sde <dir>
    [--material-efficiency|-me N] [--time-efficiency|-te N]
    [--display-waste|-waste]`
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run_recipe(name, *flags):
    return subprocess.run(
        [sys.executable, ENTRY, "recipe", name, "--sde", SDE, *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), "bad table line: %r" % line
    return [c.strip() for c in s.strip("|").split("|")]


def parse(proc):
    assert proc.returncode == 0, "exit %d\nstdout:\n%s\nstderr:\n%s" % (
        proc.returncode, proc.stdout, proc.stderr)
    lines = proc.stdout.rstrip().splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, "no 'ITEM:' line in output:\n" + proc.stdout
    block = lines[starts[-1]:]
    assert block[6] == "Recipe:"
    assert block[7].startswith("Activity: ")
    assert block[9].startswith("Run Time: ")
    table = block[10:]
    header = _cells(table[0])
    sep = _cells(table[1])
    assert len(sep) == len(header)
    for c in sep:
        assert c and set(c) <= set(":-") and "-" in c, "bad separator: %r" % table[1]
    rows = [tuple(_cells(l)) for l in table[2:]]
    for r in rows:
        assert len(r) == len(header), "row/header width mismatch: %r" % (r,)
    return {
        "item": block[0][len("ITEM: "):].strip(),
        "activity": block[7][len("Activity: "):].strip(),
        "run_time": block[9][len("Run Time: "):].strip(),
        "header": header,
        "rows": rows,
    }


NAGA_ITEMS = ["Isogen", "Megacyte", "Mexallon", "Nocxium", "Pyerite",
              "Tritanium", "Zydrine"]
NAGA_QTY = {
    0: ["26000", "520", "234000", "10400", "1300000", "3640000", "2600"],
    5: ["24700", "494", "222300", "9880", "1235000", "3458000", "2470"],
    10: ["23400", "468", "210600", "9360", "1170000", "3276000", "2340"],
}


def naga_rows(me):
    return [(n, q, "No") for n, q in zip(NAGA_ITEMS, NAGA_QTY[me])]


# ---------------------------------------------------------------- ME --------

@pytest.mark.parametrize("me", [0, 5, 10])
def test_naga_material_efficiency_long_flag(me):
    got = parse(run_recipe("Naga", "--material-efficiency", str(me)))
    assert got["header"] == ["Item", "Quantity", "Buildable"]
    assert got["rows"] == naga_rows(me)
    assert got["run_time"] == "250"


@pytest.mark.parametrize("me", [5, 10])
def test_naga_material_efficiency_short_flag(me):
    got = parse(run_recipe("Naga", "-me", str(me)))
    assert got["rows"] == naga_rows(me)
    assert got["run_time"] == "250"


def test_me_rounds_up_per_material():
    # 82*.95=77.9, 222*.95=210.9, 36*.95=34.2, 444*.95=421.8, 556*.95=528.2
    got = parse(run_recipe("R.A.M.- Ammunition Tech", "-me", "5"))
    assert got["rows"] == [
        ("Isogen", "78", "No"),
        ("Mexallon", "211", "No"),
        ("Nocxium", "35", "No"),
        ("Pyerite", "422", "No"),
        ("Tritanium", "529", "No"),
    ]


def test_me_never_goes_below_one_and_rounds_up():
    got = parse(run_recipe("Barrage L", "-me", "10"))
    assert got["rows"] == [
        ("Fernite Carbide", "2700", "Yes"),
        ("Fullerides", "1080", "Yes"),
        ("Morphite", "14", "No"),          # 13.5 -> 14
        ("R.A.M.- Ammunition Tech", "1", "Yes"),  # 0.9 -> 1
    ]


def test_me_small_quantities_floor_at_one():
    got = parse(run_recipe("Nanite Repair Paste", "-me", "10"))
    assert got["rows"] == [
        ("Data Chips", "1", "No"),
        ("Gel-Matrix Biopaste", "1", "No"),
        ("Nanites", "4", "No"),  # 3.6 -> 4
    ]


def test_me_does_not_affect_reactions():
    got = parse(run_recipe("Fernite Carbide", "-me", "10"))
    assert got["activity"] == "Reactions"
    assert got["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


# ---------------------------------------------------------------- TE --------

def test_naga_time_efficiency_long_flag():
    got = parse(run_recipe("Naga", "--time-efficiency", "20"))
    assert got["run_time"] == "200"
    assert got["rows"] == naga_rows(0)


def test_naga_time_efficiency_short_flag():
    got = parse(run_recipe("Naga", "-te", "10"))
    assert got["run_time"] == "225"  # 15000s * 0.9 = 13500s
    assert got["rows"] == naga_rows(0)


def test_te_zero_keeps_time():
    got = parse(run_recipe("Naga", "-te", "0"))
    assert got["run_time"] == "250"


def test_te_run_time_rounds_up_to_minute():
    # 2500s * 0.8 = 2000s = 33.33 min -> 34
    got = parse(run_recipe("R.A.M.- Ammunition Tech", "-te", "20"))
    assert got["run_time"] == "34"


def test_naga_me_and_te_combined():
    got = parse(run_recipe("Naga", "-me", "10", "-te", "20"))
    assert got["run_time"] == "200"
    assert got["rows"] == naga_rows(10)


def test_naga_me_and_te_combined_long_flags():
    got = parse(run_recipe("Naga", "--material-efficiency", "10",
                           "--time-efficiency", "20"))
    assert got["run_time"] == "200"
    assert got["rows"] == naga_rows(10)


# ------------------------------------------------------------- waste --------

NAGA_WASTE_ME5 = ["1300", "26", "11700", "520", "65000", "182000", "130"]


def test_naga_display_waste_long_flag():
    got = parse(run_recipe("Naga", "-me", "5", "--display-waste"))
    assert got["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert got["rows"] == [
        (n, q, w, "No")
        for n, q, w in zip(NAGA_ITEMS, NAGA_QTY[5], NAGA_WASTE_ME5)
    ]
    assert got["run_time"] == "250"


def test_naga_display_waste_short_flag():
    got = parse(run_recipe("Naga", "-me", "5", "-waste"))
    assert got["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    assert [r[2] for r in got["rows"]] == NAGA_WASTE_ME5


def test_waste_at_default_me_is_difference_to_max_me():
    got = parse(run_recipe("Naga", "-waste"))
    assert got["header"] == ["Item", "Quantity", "Waste", "Buildable"]
    expected = [str(int(a) - int(b)) for a, b in zip(NAGA_QTY[0], NAGA_QTY[10])]
    assert got["rows"] == [
        (n, q, w, "No") for n, q, w in zip(NAGA_ITEMS, NAGA_QTY[0], expected)
    ]


def test_waste_is_zero_at_max_me():
    got = parse(run_recipe("Naga", "-me", "10", "-waste"))
    assert got["rows"] == [(n, q, "0", "No") for n, q in zip(NAGA_ITEMS, NAGA_QTY[10])]


def test_waste_with_rounding_and_floor():
    got = parse(run_recipe("Barrage L", "-waste"))
    assert got["rows"] == [
        ("Fernite Carbide", "3000", "300", "Yes"),
        ("Fullerides", "1200", "120", "Yes"),
        ("Morphite", "15", "1", "No"),
        ("R.A.M.- Ammunition Tech", "1", "0", "Yes"),
    ]


def test_no_waste_column_without_flag():
    got = parse(run_recipe("Naga", "-me", "5"))
    assert got["header"] == ["Item", "Quantity", "Buildable"]


# -------------------------------------------------------- validation --------

@pytest.mark.parametrize("flags", [
    ["-me", "11"],
    ["-me", "-1"],
    ["-me", "abc"],
    ["--material-efficiency", "2.5"],
    ["-te", "5"],
    ["-te", "22"],
    ["-te", "-2"],
    ["--time-efficiency", "x"],
])
def test_invalid_efficiency_values_rejected(flags):
    proc = run_recipe("Naga", *flags)
    assert proc.returncode != 0
    assert "ITEM: Naga" not in proc.stdout
