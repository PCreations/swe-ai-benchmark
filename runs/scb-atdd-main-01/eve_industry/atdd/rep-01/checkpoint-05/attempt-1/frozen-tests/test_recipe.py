"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
TIMEOUT = 50


def run_recipe(name):
    proc = subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), "recipe", name, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    return proc


def parse_block(stdout):
    """Parse the canonical block, which must be the final lines of stdout."""
    lines = stdout.rstrip().splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, "no ITEM: line in output:\n" + stdout
    block = lines[starts[-1]:]
    assert len(block) >= 12, "block too short:\n" + "\n".join(block)
    hdr = {}
    for idx, label in enumerate(["ITEM", "Group", "Market Group", "Tech Level", "Volume"]):
        prefix = label + ": "
        assert block[idx].startswith(prefix), (idx, block[idx])
        hdr[label] = block[idx][len(prefix):].strip()
    assert block[5].strip() == "", block[5]
    assert block[6].strip() == "Recipe:", block[6]
    for idx, label in [(7, "Activity"), (8, "Output Quantity"), (9, "Run Time")]:
        prefix = label + ": "
        assert block[idx].startswith(prefix), (idx, block[idx])
        hdr[label] = block[idx][len(prefix):].strip()

    def cells(line):
        s = line.strip()
        assert s.startswith("|") and s.endswith("|"), line
        return [c.strip() for c in s[1:-1].split("|")]

    assert cells(block[10]) == ["Item", "Quantity", "Buildable"], block[10]
    sep = cells(block[11])
    assert len(sep) == 3, block[11]
    for c in sep:
        assert c and set(c) <= set(":-") and "-" in c, block[11]
    rows = [tuple(cells(l)) for l in block[12:]]
    for r in rows:
        assert len(r) == 3, r
    hdr["rows"] = rows
    return hdr


def check(name, item, group, market, tech, volume, activity, qty, minutes, rows):
    proc = run_recipe(name)
    assert proc.returncode == 0, proc.stderr
    b = parse_block(proc.stdout)
    assert b["ITEM"] == item
    assert b["Group"] == group
    assert b["Market Group"] == market
    assert b["Tech Level"] == tech
    assert float(b["Volume"]) == pytest.approx(volume)
    assert b["Activity"] == activity
    assert b["Output Quantity"] == str(qty)
    assert b["Run Time"] == str(minutes)
    assert b["rows"] == rows
    return b


NAGA_ROWS = [
    ("Isogen", "26000", "No"),
    ("Megacyte", "520", "No"),
    ("Mexallon", "234000", "No"),
    ("Nocxium", "10400", "No"),
    ("Pyerite", "1300000", "No"),
    ("Tritanium", "3640000", "No"),
    ("Zydrine", "2600", "No"),
]

NAGA = dict(
    item="Naga (4306)",
    group="Ship > Attack Battlecruiser",
    market="Ships > Battlecruisers > Standard Battlecruisers > Caldari",
    tech="Tech I",
    volume=15000.0,
    activity="Manufacturing",
    qty=1,
    minutes=250,
    rows=NAGA_ROWS,
)

BARRAGE = dict(
    item="Barrage L (12775)",
    group="Charge > Advanced Autocannon Ammo",
    market="Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
    tech="Tech II",
    volume=0.025,
    activity="Manufacturing",
    qty=5000,
    minutes=240,
    rows=[
        ("Fernite Carbide", "3000", "Yes"),
        ("Fullerides", "1200", "Yes"),
        ("Morphite", "15", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ],
)

FERNITE = dict(
    item="Fernite Carbide (16673)",
    group="Material > Composite",
    market="Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials",
    tech="Tech I",
    volume=0.01,
    activity="Reactions",
    qty=10000,
    minutes=180,
    rows=[
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ],
)


def test_naga_product():
    check("Naga", **NAGA)


def test_naga_by_blueprint_name():
    check("Naga Blueprint", **NAGA)


def test_naga_volume_is_packaged_not_invtypes():
    proc = run_recipe("Naga")
    b = parse_block(proc.stdout)
    assert float(b["Volume"]) != pytest.approx(252000.0)
    assert float(b["Volume"]) == pytest.approx(15000.0)


def test_barrage_by_blueprint_name():
    check("Barrage L Blueprint", **BARRAGE)


def test_barrage_by_product_name():
    check("Barrage L", **BARRAGE)


def test_fernite_carbide_reaction():
    check("Fernite Carbide", **FERNITE)


def test_fernite_carbide_by_formula_name():
    check("Fernite Carbide Reaction Formula", **FERNITE)


def test_run_time_rounded_up():
    # Plasma Thruster blueprint takes 150 seconds -> ceil(2.5) = 3 minutes.
    check(
        "Plasma Thruster",
        item="Plasma Thruster (11530)",
        group="Commodity > Construction Components",
        market="Manufacture & Research > Components > Advanced Components > Minmatar",
        tech="Tech I",
        volume=1.0,
        activity="Manufacturing",
        qty=1,
        minutes=3,
        rows=[
            ("Fernite Carbide", "13", "Yes"),
            ("Ferrogel", "1", "Yes"),
            ("Phenolic Composites", "3", "Yes"),
        ],
    )


def test_no_market_group_and_published_only():
    # Two types share this name; only the published one (33087) is valid.
    check(
        "Advanced Cerebral Accelerator",
        item="Advanced Cerebral Accelerator (33087)",
        group="Implant > Booster",
        market="None",
        tech="Tech I",
        volume=1.0,
        activity="Manufacturing",
        qty=1,
        minutes=10,
        rows=[
            ("Megacyte", "8", "No"),
            ("Pure Improved Crash Booster", "13", "Yes"),
        ],
    )


def test_tech_iii_ship_packaged_volume():
    check(
        "Proteus",
        item="Proteus (29988)",
        group="Ship > Strategic Cruiser",
        market="Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente",
        tech="Tech III",
        volume=5000.0,
        activity="Manufacturing",
        qty=1,
        minutes=5000,
        rows=[
            ("Electromechanical Interface Nexus", "8", "Yes"),
            ("Emergent Neurovisual Interface", "2", "Yes"),
            ("Fullerene Intercalated Sheets", "8", "Yes"),
            ("Fulleroferrocene Power Conduits", "3", "Yes"),
            ("Metallofullerene Plating", "16", "Yes"),
            ("Nanowire Composites", "21", "Yes"),
            ("Neurovisual Output Analyzer", "2", "Yes"),
            ("R.A.M.- Starship Tech", "15", "Yes"),
            ("Superconducting Magnetometric Amplifier", "12", "Yes"),
        ],
    )


def test_tech_ii_ship_mixed_buildable():
    check(
        "Sabre Blueprint",
        item="Sabre (22456)",
        group="Ship > Interdictor",
        market="Ships > Destroyers > Advanced Destroyers > Interdictors > Minmatar",
        tech="Tech II",
        volume=5000.0,
        activity="Manufacturing",
        qty=1,
        minutes=3000,
        rows=[
            ("Construction Blocks", "23", "No"),
            ("Deflection Shield Emitter", "38", "Yes"),
            ("Electrolytic Capacitor Unit", "150", "Yes"),
            ("Fernite Carbide Composite Armor Plate", "1500", "Yes"),
            ("Ladar Sensor Cluster", "75", "Yes"),
            ("Morphite", "15", "No"),
            ("Nanomechanical Microprocessor", "360", "Yes"),
            ("Nuclear Reactor Unit", "15", "Yes"),
            ("Plasma Thruster", "60", "Yes"),
            ("R.A.M.- Starship Tech", "9", "Yes"),
            ("Thrasher", "1", "Yes"),
        ],
    )


def test_tech_iii_subsystem_non_ship_volume():
    check(
        "Tengu Defensive - Covert Reconfiguration",
        item="Tengu Defensive - Covert Reconfiguration (45589)",
        group="Subsystem > Defensive Subsystem",
        market="Ship and Module Modifications > Subsystems > Caldari Subsystems > Caldari Defensive Subsystems",
        tech="Tech III",
        volume=40.0,
        activity="Manufacturing",
        qty=1,
        minutes=100,
        rows=[
            ("Fullerene Intercalated Sheets", "1", "Yes"),
            ("Fulleroferrocene Power Conduits", "1", "Yes"),
            ("Metallofullerene Plating", "1", "Yes"),
            ("Nanowire Composites", "1", "Yes"),
            ("Neurovisual Output Analyzer", "1", "Yes"),
            ("Reinforced Metallofullerene Alloys", "7", "Yes"),
        ],
    )


def test_name_matching_is_case_sensitive():
    proc = run_recipe("naga")
    lines = proc.stdout.rstrip().splitlines()
    assert not any(l.startswith("ITEM: Naga (4306)") for l in lines)


def test_output_is_deterministic():
    a = run_recipe("Barrage L Blueprint")
    b = run_recipe("Barrage L Blueprint")
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout
