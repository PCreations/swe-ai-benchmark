"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`."""
import os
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


def recipe(name):
    proc = run("recipe", name, "--sde", str(SDE))
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return parse_block(proc.stdout)


def parse_block(out):
    lines = [l.rstrip() for l in out.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{out}"
    block = lines[starts[-1]:]
    header = block[:12]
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
    hdr_cells = [c.strip() for c in header[10].strip().strip("|").split("|")]
    assert hdr_cells == ["Item", "Quantity", "Buildable"], header[10]
    sep = header[11].strip()
    assert sep.startswith("|") and set(sep) <= set("|:- "), sep
    rows = []
    for l in block[12:]:
        s = l.strip()
        assert s.startswith("|") and s.endswith("|"), f"unexpected trailing line: {l!r}"
        cells = [c.strip() for c in s.strip("|").split("|")]
        assert len(cells) == 3, l
        rows.append(tuple(cells))
    return {
        "item": header[0][len("ITEM: "):].strip(),
        "group": header[1][len("Group: "):].strip(),
        "market": header[2][len("Market Group: "):].strip(),
        "tech": header[3][len("Tech Level: "):].strip(),
        "volume": header[4][len("Volume: "):].strip(),
        "activity": header[7][len("Activity: "):].strip(),
        "output": header[8][len("Output Quantity: "):].strip(),
        "time": header[9][len("Run Time: "):].strip(),
        "rows": rows,
    }


def test_naga_ship_product():
    b = recipe("Naga")
    assert b["item"] == "Naga (4306)"
    assert b["group"] == "Ship > Attack Battlecruiser"
    assert b["market"] == "Ships > Battlecruisers > Standard Battlecruisers > Caldari"
    assert b["tech"] == "Tech I"
    assert b["volume"] == "15000.00"
    assert b["activity"] == "Manufacturing"
    assert b["output"] == "1"
    assert b["time"] == "250"
    assert b["rows"] == [
        ("Isogen", "26000", "No"),
        ("Megacyte", "520", "No"),
        ("Mexallon", "234000", "No"),
        ("Nocxium", "10400", "No"),
        ("Pyerite", "1300000", "No"),
        ("Tritanium", "3640000", "No"),
        ("Zydrine", "2600", "No"),
    ]


def test_barrage_l_blueprint_name_resolves_to_product():
    b = recipe("Barrage L Blueprint")
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    assert b["tech"] == "Tech II"
    assert b["volume"] == "0.025"
    assert b["activity"] == "Manufacturing"
    assert b["output"] == "5000"
    assert b["time"] == "240"
    assert b["rows"] == [
        ("Fernite Carbide", "3000", "Yes"),
        ("Fullerides", "1200", "Yes"),
        ("Morphite", "15", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_barrage_l_product_name_same_as_blueprint():
    assert recipe("Barrage L") == recipe("Barrage L Blueprint")


FERNITE_ROWS = [
    ("Ceramic Powder", "100", "Yes"),
    ("Fernite Alloy", "100", "Yes"),
    ("Hydrogen Fuel Block", "5", "Yes"),
]


def test_fernite_carbide_reaction():
    # The SDE also contains an unpublished "Fernite Carbide Reaction" blueprint
    # which must be ignored in favour of the published Reaction Formula.
    b = recipe("Fernite Carbide")
    assert b["item"] == "Fernite Carbide (16673)"
    assert b["group"] == "Material > Composite"
    assert b["market"] == "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials"
    assert b["tech"] == "Tech I"
    assert b["volume"] == "0.01"
    assert b["activity"] == "Reactions"
    assert b["output"] == "10000"
    assert b["time"] == "180"
    assert b["rows"] == FERNITE_ROWS


def test_reaction_formula_name_resolves_to_product():
    b = recipe("Fernite Carbide Reaction Formula")
    assert b["item"] == "Fernite Carbide (16673)"
    assert b["activity"] == "Reactions"
    assert b["output"] == "10000"
    assert b["time"] == "180"
    assert b["rows"] == FERNITE_ROWS


def test_tech_iii_strategic_cruiser():
    b = recipe("Legion")
    assert b["item"] == "Legion (29986)"
    assert b["group"] == "Ship > Strategic Cruiser"
    assert b["market"] == "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Amarr"
    assert b["tech"] == "Tech III"
    # packaged volume from ship_volumes.yaml, not invTypes (118000)
    assert float(b["volume"]) == pytest.approx(5000.0)
    assert b["activity"] == "Manufacturing"
    assert b["output"] == "1"
    assert b["time"] == "5000"
    assert b["rows"] == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "16", "Yes"),
        ("Nanowire Composites", "21", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "15", "Yes"),
        ("Superconducting Radar Amplifier", "12", "Yes"),
    ]


def test_tech_iii_tactical_destroyer_volume():
    b = recipe("Svipul")
    assert b["item"] == "Svipul (34562)"
    assert b["group"] == "Ship > Tactical Destroyer"
    assert b["tech"] == "Tech III"
    assert float(b["volume"]) == pytest.approx(5000.0)
    assert b["time"] == "3000"


def test_run_time_rounded_up_to_minutes():
    # Plasma Thruster blueprint takes 150 seconds -> 3 minutes
    b = recipe("Plasma Thruster")
    assert b["item"] == "Plasma Thruster (11530)"
    assert b["group"] == "Commodity > Construction Components"
    assert b["market"] == "Manufacture & Research > Components > Advanced Components > Minmatar"
    assert b["tech"] == "Tech I"
    assert float(b["volume"]) == pytest.approx(1.0)
    assert b["activity"] == "Manufacturing"
    assert b["output"] == "1"
    assert b["time"] == "3"
    assert b["rows"] == [
        ("Fernite Carbide", "13", "Yes"),
        ("Ferrogel", "1", "Yes"),
        ("Phenolic Composites", "3", "Yes"),
    ]


def test_market_group_none_and_default_tech_level():
    b = recipe("Advanced Cerebral Accelerator")
    assert b["item"] == "Advanced Cerebral Accelerator (33087)"
    assert b["group"] == "Implant > Booster"
    assert b["market"] == "None"
    assert b["tech"] == "Tech I"
    assert b["time"] == "10"
    assert b["rows"] == [
        ("Megacyte", "8", "No"),
        ("Pure Improved Crash Booster", "13", "Yes"),
    ]


def test_free_form_output_allowed_but_block_is_last():
    proc = run("recipe", "Naga", "--sde", str(SDE))
    assert proc.returncode == 0, proc.stderr
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    assert lines[-1].replace(" ", "").startswith("|Zydrine|2600|No|")


def test_name_matching_is_case_sensitive():
    proc = run("recipe", "naga", "--sde", str(SDE))
    assert "ITEM: Naga (4306)" not in proc.stdout
