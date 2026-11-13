"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`.

The fixture SDE in ``sde_fixture/`` is a subset of the real Static Data Export
(Naga, Barrage L, Fernite Carbide, Caracal and everything needed to resolve
their recipes) plus a few synthetic items (type IDs 990001+) that exercise
edge cases: run-time rounding, case-insensitive sorting, missing market group,
missing meta type, Tech III, and unpublished items.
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


def parse_block(stdout):
    """Return the canonical block (list of right-stripped lines) at the end of stdout."""
    lines = [ln.rstrip() for ln in stdout.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("ITEM: ")]
    assert starts, "no 'ITEM:' line in output:\n" + stdout
    return lines[starts[-1]:]


def cells(line):
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse_report(stdout):
    block = parse_block(stdout)
    assert len(block) >= 12, "block too short:\n" + "\n".join(block)
    hdr = block[:10]
    report = {}
    labels = ["ITEM", "Group", "Market Group", "Tech Level", "Volume"]
    for label, line in zip(labels, hdr[:5]):
        prefix = label + ": "
        assert line.startswith(prefix), f"expected {prefix!r}, got {line!r}"
        report[label] = line[len(prefix):].strip()
    assert hdr[5] == "", f"expected blank line, got {hdr[5]!r}"
    assert hdr[6] == "Recipe:", f"expected 'Recipe:', got {hdr[6]!r}"
    for label, line in zip(["Activity", "Output Quantity", "Run Time"], hdr[7:10]):
        prefix = label + ": "
        assert line.startswith(prefix), f"expected {prefix!r}, got {line!r}"
        report[label] = line[len(prefix):].strip()
    assert cells(block[10]) == ["Item", "Quantity", "Buildable"], block[10]
    sep = cells(block[11])
    assert len(sep) == 3 and all(re.fullmatch(r":?-+:?", c) for c in sep), block[11]
    rows = []
    for line in block[12:]:
        c = cells(line)
        assert len(c) == 3, f"row must have 3 cells: {line!r}"
        rows.append(tuple(c))
    report["rows"] = rows
    return report


def check(report, item, group, market, tech, volume, activity, qty, minutes, rows):
    assert report["ITEM"] == item
    assert report["Group"] == group
    assert report["Market Group"] == market
    assert report["Tech Level"] == tech
    assert float(report["Volume"]) == pytest.approx(volume)
    assert report["Activity"] == activity
    assert report["Output Quantity"] == str(qty)
    assert report["Run Time"] == str(minutes)
    assert report["rows"] == rows


NAGA_ROWS = [
    ("Isogen", "26000", "No"),
    ("Megacyte", "520", "No"),
    ("Mexallon", "234000", "No"),
    ("Nocxium", "10400", "No"),
    ("Pyerite", "1300000", "No"),
    ("Tritanium", "3640000", "No"),
    ("Zydrine", "2600", "No"),
]

BARRAGE_ROWS = [
    ("Fernite Carbide", "3000", "Yes"),
    ("Fullerides", "1200", "Yes"),
    ("Morphite", "15", "No"),
    ("R.A.M.- Ammunition Tech", "1", "Yes"),
]

FERNITE_ROWS = [
    ("Ceramic Powder", "100", "Yes"),
    ("Fernite Alloy", "100", "Yes"),
    ("Hydrogen Fuel Block", "5", "Yes"),
]


def expect_naga(report):
    check(report, "Naga (4306)", "Ship > Attack Battlecruiser",
          "Ships > Battlecruisers > Standard Battlecruisers > Caldari",
          "Tech I", 15000.0, "Manufacturing", 1, 250, NAGA_ROWS)


def expect_barrage(report):
    check(report, "Barrage L (12775)", "Charge > Advanced Autocannon Ammo",
          "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
          "Tech II", 0.025, "Manufacturing", 5000, 240, BARRAGE_ROWS)


def expect_fernite(report):
    check(report, "Fernite Carbide (16673)", "Material > Composite",
          "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials",
          "Tech I", 0.01, "Reactions", 10000, 180, FERNITE_ROWS)


# --- Spec examples -----------------------------------------------------------

def test_naga_by_product_name():
    r = run("recipe", "Naga")
    assert r.returncode == 0, r.stderr
    expect_naga(parse_report(r.stdout))


def test_naga_by_blueprint_name():
    r = run("recipe", "Naga Blueprint")
    assert r.returncode == 0, r.stderr
    expect_naga(parse_report(r.stdout))


def test_barrage_by_blueprint_name():
    r = run("recipe", "Barrage L Blueprint")
    assert r.returncode == 0, r.stderr
    expect_barrage(parse_report(r.stdout))


def test_barrage_by_product_name():
    r = run("recipe", "Barrage L")
    assert r.returncode == 0, r.stderr
    expect_barrage(parse_report(r.stdout))


def test_fernite_carbide_reaction():
    r = run("recipe", "Fernite Carbide")
    assert r.returncode == 0, r.stderr
    expect_fernite(parse_report(r.stdout))


def test_fernite_carbide_by_reaction_formula_name():
    r = run("recipe", "Fernite Carbide Reaction Formula")
    assert r.returncode == 0, r.stderr
    expect_fernite(parse_report(r.stdout))


# --- Additional behaviour ----------------------------------------------------

def test_caracal_ship_packaged_volume_and_meta_tech1():
    r = run("recipe", "Caracal")
    assert r.returncode == 0, r.stderr
    check(parse_report(r.stdout), "Caracal (621)", "Ship > Cruiser",
          "Ships > Cruisers > Standard Cruisers > Caldari", "Tech I", 10000.0,
          "Manufacturing", 1, 200, [
              ("Isogen", "10000", "No"),
              ("Megacyte", "140", "No"),
              ("Mexallon", "36000", "No"),
              ("Nocxium", "1500", "No"),
              ("Pyerite", "180000", "No"),
              ("Tritanium", "540000", "No"),
              ("Zydrine", "350", "No"),
          ])


def test_intermediate_reaction_product():
    r = run("recipe", "Fullerides")
    assert r.returncode == 0, r.stderr
    # The inputs of Fullerides are present in the fixture but their own
    # recipes are not, so only header-level facts are asserted here.
    rep = parse_report(r.stdout)
    assert rep["ITEM"] == "Fullerides (16679)"
    assert rep["Activity"] == "Reactions"
    assert rep["Output Quantity"] == "3000"
    assert rep["Run Time"] == "180"


def test_synthetic_rounding_sorting_no_market_group_default_tech():
    # 61 seconds -> 2 minutes; case-insensitive sort; no market group -> None;
    # no meta type -> Tech I; non-ship volume from invTypes; no thousands separators.
    r = run("recipe", "Test Widget")
    assert r.returncode == 0, r.stderr
    check(parse_report(r.stdout), "Test Widget (990001)", "Testing > Test Widgets",
          "None", "Tech I", 2.5, "Manufacturing", 3, 2, [
              ("Alpha Part", "1000000", "No"),
              ("beta Part", "7", "Yes"),
              ("Tritanium", "12", "No"),
          ])


def test_synthetic_by_blueprint_name():
    r = run("recipe", "Test Widget Blueprint")
    assert r.returncode == 0, r.stderr
    rep = parse_report(r.stdout)
    assert rep["ITEM"] == "Test Widget (990001)"
    assert rep["Run Time"] == "2"


def test_exact_minutes_not_rounded_up_and_tech3():
    # 3600 s is exactly 60 minutes; only manufacturing materials are listed
    # (the research activity rows of the blueprint are ignored).
    r = run("recipe", "Test Gizmo")
    assert r.returncode == 0, r.stderr
    check(parse_report(r.stdout), "Test Gizmo (990006)", "Testing > Test Widgets",
          "Test Root > Test Branch > Test Leaf", "Tech III", 7.25,
          "Manufacturing", 1, 60, [("Alpha Part", "2", "No")])


def test_block_is_last_output():
    r = run("recipe", "Naga")
    assert r.returncode == 0, r.stderr
    lines = [ln.rstrip() for ln in r.stdout.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    assert lines[-1].startswith("| Zydrine")


def test_name_matching_is_case_sensitive():
    r = run("recipe", "naga")
    assert "ITEM: Naga (4306)" not in r.stdout


def test_unpublished_item_is_not_valid():
    r = run("recipe", "Hidden Part")
    assert "ITEM: Hidden Part" not in r.stdout


# --- Optional: full SDE shipped with the task, if present ---------------------

real_sde = pytest.mark.skipif(
    not os.path.isfile(os.path.join(REAL_SDE, "invTypes.csv.bz2")),
    reason="full SDE not present",
)


@real_sde
def test_real_sde_naga():
    r = run("recipe", "Naga", sde=REAL_SDE)
    assert r.returncode == 0, r.stderr
    expect_naga(parse_report(r.stdout))


@real_sde
def test_real_sde_barrage_blueprint():
    r = run("recipe", "Barrage L Blueprint", sde=REAL_SDE)
    assert r.returncode == 0, r.stderr
    expect_barrage(parse_report(r.stdout))


@real_sde
def test_real_sde_fernite_carbide():
    r = run("recipe", "Fernite Carbide", sde=REAL_SDE)
    assert r.returncode == 0, r.stderr
    expect_fernite(parse_report(r.stdout))
