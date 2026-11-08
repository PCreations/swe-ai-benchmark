"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`.

Tests only use the public CLI. The SDE fixture is a copy of the provided
Static Data Export located in tests/acceptance/sde.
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


def run_recipe(name):
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "recipe", name, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return proc.stdout


def parse_block(stdout):
    """Return the canonical block (lines from the last 'ITEM:' line to the end)."""
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    while lines and lines[-1].strip() == "":
        lines.pop()
    idx = None
    for i, l in enumerate(lines):
        if l.startswith("ITEM: "):
            idx = i
    assert idx is not None, f"no ITEM: line in output:\n{stdout}"
    return lines[idx:]


def parse_report(stdout):
    block = parse_block(stdout)
    # Fixed header section: 5 lines, blank, Recipe:, Activity, Output, Run Time
    assert len(block) >= 12, "block too short:\n" + "\n".join(block)
    header = block[:10]
    assert header[0].startswith("ITEM: ")
    assert header[1].startswith("Group: ")
    assert header[2].startswith("Market Group: ")
    assert header[3].startswith("Tech Level: ")
    assert header[4].startswith("Volume: ")
    assert header[5].strip() == ""
    assert header[6] == "Recipe:"
    assert header[7].startswith("Activity: ")
    assert header[8].startswith("Output Quantity: ")
    assert header[9].startswith("Run Time: ")

    table = block[10:]
    cells = lambda row: [c.strip() for c in row.strip().strip("|").split("|")]
    for row in table:
        assert row.strip().startswith("|") and row.strip().endswith("|"), row
    assert cells(table[0]) == ["Item", "Quantity", "Buildable"]
    sep = cells(table[1])
    assert len(sep) == 3 and all(re.fullmatch(r":?-+:?", c) for c in sep), table[1]
    rows = [tuple(cells(r)) for r in table[2:]]
    for r in rows:
        assert len(r) == 3, r
    return {
        "item": header[0][len("ITEM: "):],
        "group": header[1][len("Group: "):],
        "market_group": header[2][len("Market Group: "):],
        "tech": header[3][len("Tech Level: "):],
        "volume": header[4][len("Volume: "):],
        "activity": header[7][len("Activity: "):],
        "output": header[8][len("Output Quantity: "):],
        "run_time": header[9][len("Run Time: "):],
        "rows": rows,
    }


NAGA_ROWS = [
    ("Isogen", "26000", "No"),
    ("Megacyte", "520", "No"),
    ("Mexallon", "234000", "No"),
    ("Nocxium", "10400", "No"),
    ("Pyerite", "1300000", "No"),
    ("Tritanium", "3640000", "No"),
    ("Zydrine", "2600", "No"),
]


@pytest.mark.parametrize("name", ["Naga", "Naga Blueprint"])
def test_naga_ship_recipe(name):
    r = parse_report(run_recipe(name))
    assert r["item"] == "Naga (4306)"
    assert r["group"] == "Ship > Attack Battlecruiser"
    assert r["market_group"] == "Ships > Battlecruisers > Standard Battlecruisers > Caldari"
    assert r["tech"] == "Tech I"
    # Packaged volume from ship_volumes.yaml, not invTypes (252000)
    assert float(r["volume"]) == pytest.approx(15000.0)
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "1"
    assert r["run_time"] == "250"
    assert r["rows"] == NAGA_ROWS


BARRAGE_ROWS = [
    ("Fernite Carbide", "3000", "Yes"),
    ("Fullerides", "1200", "Yes"),
    ("Morphite", "15", "No"),
    ("R.A.M.- Ammunition Tech", "1", "Yes"),
]


@pytest.mark.parametrize("name", ["Barrage L Blueprint", "Barrage L"])
def test_barrage_l_tech2_recipe(name):
    r = parse_report(run_recipe(name))
    assert r["item"] == "Barrage L (12775)"
    assert r["group"] == "Charge > Advanced Autocannon Ammo"
    assert r["market_group"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert r["tech"] == "Tech II"
    assert float(r["volume"]) == pytest.approx(0.025)
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "5000"
    assert r["run_time"] == "240"
    assert r["rows"] == BARRAGE_ROWS


FERNITE_ROWS = [
    ("Ceramic Powder", "100", "Yes"),
    ("Fernite Alloy", "100", "Yes"),
    ("Hydrogen Fuel Block", "5", "Yes"),
]


@pytest.mark.parametrize("name", ["Fernite Carbide", "Fernite Carbide Reaction Formula"])
def test_fernite_carbide_reaction(name):
    r = parse_report(run_recipe(name))
    assert r["item"] == "Fernite Carbide (16673)"
    assert r["group"] == "Material > Composite"
    assert r["market_group"] == (
        "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials"
    )
    assert r["tech"] == "Tech I"
    assert float(r["volume"]) == pytest.approx(0.01)
    assert r["activity"] == "Reactions"
    assert r["output"] == "10000"
    assert r["run_time"] == "180"
    assert r["rows"] == FERNITE_ROWS


def test_tech3_strategic_cruiser_uses_packaged_volume():
    r = parse_report(run_recipe("Loki"))
    assert r["item"] == "Loki (29990)"
    assert r["group"] == "Ship > Strategic Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Minmatar"
    )
    assert r["tech"] == "Tech III"
    assert float(r["volume"]) == pytest.approx(5000.0)
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "1"
    assert r["run_time"] == "5000"
    assert r["rows"] == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "16", "Yes"),
        ("Nanowire Composites", "21", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "15", "Yes"),
        ("Superconducting Ladar Amplifier", "12", "Yes"),
    ]


def test_run_time_is_rounded_up_to_whole_minutes():
    # Plasma Thruster Blueprint takes 150 seconds -> 2.5 min -> 3
    r = parse_report(run_recipe("Plasma Thruster"))
    assert r["item"] == "Plasma Thruster (11530)"
    assert r["group"] == "Commodity > Construction Components"
    assert r["market_group"] == (
        "Manufacture & Research > Components > Advanced Components > Minmatar"
    )
    assert r["tech"] == "Tech I"  # no meta type entry -> default
    assert float(r["volume"]) == pytest.approx(1.0)
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "1"
    assert r["run_time"] == "3"
    assert r["rows"] == [
        ("Fernite Carbide", "13", "Yes"),
        ("Ferrogel", "1", "Yes"),
        ("Phenolic Composites", "3", "Yes"),
    ]


def test_no_market_group_and_unpublished_duplicate_ignored():
    # Two types are named "Advanced Cerebral Accelerator"; only 33087 is published.
    r = parse_report(run_recipe("Advanced Cerebral Accelerator"))
    assert r["item"] == "Advanced Cerebral Accelerator (33087)"
    assert r["group"] == "Implant > Booster"
    assert r["market_group"] == "None"
    assert r["tech"] == "Tech I"
    assert float(r["volume"]) == pytest.approx(1.0)
    assert r["activity"] == "Manufacturing"
    assert r["output"] == "1"
    assert r["run_time"] == "10"
    assert r["rows"] == [
        ("Megacyte", "8", "No"),
        ("Pure Improved Crash Booster", "13", "Yes"),
    ]


def test_output_ends_with_block():
    out = run_recipe("Naga")
    last = [l for l in out.rstrip("\n").split("\n") if l.strip()][-1]
    assert [c.strip() for c in last.strip().strip("|").split("|")] == [
        "Zydrine", "2600", "No",
    ]


def test_output_is_deterministic():
    assert parse_block(run_recipe("Barrage L")) == parse_block(run_recipe("Barrage L"))
