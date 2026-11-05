"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`.

Tests only use the public CLI. The SDE fixture lives in tests/acceptance/sde.
"""
import bz2
import csv
import io
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run(*args, sde=SDE):
    return subprocess.run(
        [sys.executable, ENTRY, *args, "--sde", sde],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
    )


def split_row(line):
    line = line.strip()
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse_block(stdout):
    """Parse the canonical block that must end the output."""
    lines = stdout.rstrip("\n").split("\n")
    lines = [l.rstrip() for l in lines]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]

    assert block[0].startswith("ITEM: ")
    assert block[1].startswith("Group: ")
    assert block[2].startswith("Market Group: ")
    assert block[3].startswith("Tech Level: ")
    assert block[4].startswith("Volume: ")
    assert block[5] == ""
    assert block[6] == "Recipe:"
    assert block[7].startswith("Activity: ")
    assert block[8].startswith("Output Quantity: ")
    assert block[9].startswith("Run Time: ")
    assert split_row(block[10]) == ["Item", "Quantity", "Buildable"]
    sep = split_row(block[11])
    assert len(sep) == 3
    for cell in sep:
        assert cell and set(cell) <= set(":-") and "-" in cell, block[11]
    rows = [tuple(split_row(l)) for l in block[12:]]
    for r in rows:
        assert len(r) == 3, r

    return {
        "item": block[0][len("ITEM: "):],
        "group": block[1][len("Group: "):],
        "market": block[2][len("Market Group: "):],
        "tech": block[3][len("Tech Level: "):],
        "volume": block[4][len("Volume: "):],
        "activity": block[7][len("Activity: "):],
        "output_qty": block[8][len("Output Quantity: "):],
        "run_time": block[9][len("Run Time: "):],
        "rows": rows,
    }


def recipe(name, sde=SDE):
    res = run("recipe", name, sde=sde)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_block(res.stdout)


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


# ---------------------------------------------------------------- spec examples

def test_naga_product():
    b = recipe("Naga")
    assert b["item"] == "Naga (4306)"
    assert b["group"] == "Ship > Attack Battlecruiser"
    assert b["market"] == "Ships > Battlecruisers > Standard Battlecruisers > Caldari"
    assert b["tech"] == "Tech I"
    assert b["volume"] == "15000.00"
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"
    assert b["run_time"] == "250"
    assert b["rows"] == NAGA_ROWS


def test_barrage_l_blueprint_reports_product():
    b = recipe("Barrage L Blueprint")
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert b["tech"] == "Tech II"
    assert b["volume"] == "0.025"
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "5000"
    assert b["run_time"] == "240"
    assert b["rows"] == BARRAGE_ROWS


def test_fernite_carbide_reaction():
    b = recipe("Fernite Carbide")
    assert b["item"] == "Fernite Carbide (16673)"
    assert b["group"] == "Material > Composite"
    assert b["market"] == (
        "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials"
    )
    assert b["tech"] == "Tech I"
    assert b["volume"] == "0.01"
    assert b["activity"] == "Reactions"
    assert b["output_qty"] == "10000"
    assert b["run_time"] == "180"
    assert b["rows"] == FERNITE_ROWS


# ---------------------------------------------------- product / blueprint parity

def test_product_and_blueprint_give_same_block():
    assert recipe("Barrage L") == recipe("Barrage L Blueprint")


def test_naga_blueprint_gives_naga():
    b = recipe("Naga Blueprint")
    assert b["item"] == "Naga (4306)"
    assert b["rows"] == NAGA_ROWS


def test_reaction_formula_name_gives_product():
    b = recipe("Fernite Carbide Reaction Formula")
    assert b == recipe("Fernite Carbide")


# ----------------------------------------------------------------- other rules

def test_tech_iii_and_ship_packaged_volume():
    b = recipe("Tengu")
    assert b["item"] == "Tengu (29984)"
    assert b["group"] == "Ship > Strategic Cruiser"
    assert b["market"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Caldari"
    )
    assert b["tech"] == "Tech III"
    # packaged volume from ship_volumes.yaml (5000), not invTypes (92000)
    assert float(b["volume"]) == pytest.approx(5000.0)
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"
    assert b["run_time"] == "5000"
    assert b["rows"] == [
        ("Electromechanical Interface Nexus", "8", "Yes"),
        ("Emergent Neurovisual Interface", "2", "Yes"),
        ("Fullerene Intercalated Sheets", "8", "Yes"),
        ("Fulleroferrocene Power Conduits", "3", "Yes"),
        ("Metallofullerene Plating", "16", "Yes"),
        ("Nanowire Composites", "21", "Yes"),
        ("Neurovisual Output Analyzer", "2", "Yes"),
        ("R.A.M.- Starship Tech", "15", "Yes"),
        ("Superconducting Gravimetric Amplifier", "12", "Yes"),
    ]


def test_run_time_rounded_up_to_minutes():
    # 150 seconds -> 3 minutes (ceil), not 2 or 2.5
    b = recipe("Plasma Thruster")
    assert b["item"] == "Plasma Thruster (11530)"
    assert b["group"] == "Commodity > Construction Components"
    assert b["market"] == (
        "Manufacture & Research > Components > Advanced Components > Minmatar"
    )
    assert b["run_time"] == "3"
    assert float(b["volume"]) == pytest.approx(1.0)
    assert b["rows"] == [
        ("Fernite Carbide", "13", "Yes"),
        ("Ferrogel", "1", "Yes"),
        ("Phenolic Composites", "3", "Yes"),
    ]


def test_no_market_group_and_default_tech_level():
    b = recipe("Advanced Cerebral Accelerator")
    assert b["item"] == "Advanced Cerebral Accelerator (33087)"
    assert b["group"] == "Implant > Booster"
    assert b["market"] == "None"
    assert b["tech"] == "Tech I"
    assert float(b["volume"]) == pytest.approx(1.0)
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"
    assert b["run_time"] == "10"
    assert b["rows"] == [
        ("Megacyte", "8", "No"),
        ("Pure Improved Crash Booster", "13", "Yes"),
    ]


def test_materials_sorted_case_insensitively():
    # "R.A.M.- Electronics" vs "Photon Microprocessor" etc; also a Tech II module
    b = recipe("Mining Foreman Link - Harvester Capacitor Efficiency II")
    assert b["market"] == "None"
    assert b["tech"] == "Tech II"
    assert b["run_time"] == "156"
    names = [r[0] for r in b["rows"]]
    assert names == sorted(names, key=str.lower)
    assert b["rows"] == [
        ("Hypersynaptic Fibers", "17", "Yes"),
        ("Mining Foreman Link - Harvester Capacitor Efficiency I", "1", "Yes"),
        ("Morphite", "5", "No"),
        ("Nanotransistors", "33", "Yes"),
        ("Photon Microprocessor", "12", "Yes"),
        ("R.A.M.- Electronics", "1", "Yes"),
        ("Transmitter", "12", "No"),
    ]


def test_output_ends_with_block():
    res = run("recipe", "Naga")
    assert res.returncode == 0, res.stderr
    lines = [l.rstrip() for l in res.stdout.rstrip().split("\n")]
    assert lines[-1].replace(" ", "") == "|Zydrine|2600|No|"


# ------------------------------------------------------------- name matching

def test_name_matching_is_case_sensitive():
    res = run("recipe", "naga")
    assert "ITEM: Naga (4306)" not in res.stdout


def test_name_matching_is_exact():
    res = run("recipe", "Nag")
    assert "ITEM: Naga (4306)" not in res.stdout


def _copy_sde_with_unpublished(tmp_path, type_name):
    dst = tmp_path / "sde"
    shutil.copytree(SDE, dst)
    path = dst / "invTypes.csv.bz2"
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    i_name = header.index("typeName")
    i_pub = header.index("published")
    for r in rows:
        if r[i_name] == type_name:
            r[i_pub] = "0"
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    with bz2.open(path, "wt", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
    return str(dst)


def test_unpublished_items_are_not_valid(tmp_path):
    sde = _copy_sde_with_unpublished(tmp_path, "Naga")
    res = run("recipe", "Naga", sde=sde)
    assert "ITEM: Naga (4306)" not in res.stdout
    # sanity: other items still work with the modified SDE
    assert recipe("Fernite Carbide", sde=sde)["item"] == "Fernite Carbide (16673)"
