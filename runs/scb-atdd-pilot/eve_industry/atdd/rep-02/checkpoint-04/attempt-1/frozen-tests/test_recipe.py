"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`.

Uses only the public CLI. The SDE fixture lives in tests/acceptance/sde.
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run_recipe(name, sde=SDE):
    return subprocess.run(
        [sys.executable, ENTRY, "recipe", name, "--sde", sde],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def parse_block(stdout):
    """Extract the canonical block that must end the output."""
    lines = [l.rstrip() for l in stdout.rstrip().splitlines()]
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"No ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]
    header = block[:5]
    assert block[5] == "", f"Expected blank line after Volume, got {block[5]!r}"
    assert block[6] == "Recipe:"
    recipe = block[7:10]
    table = block[10:]
    assert len(table) >= 2, "Materials table missing"
    head_cells = [c.strip() for c in table[0].strip().strip("|").split("|")]
    assert head_cells == ["Item", "Quantity", "Buildable"]
    sep = table[1].strip()
    assert sep.startswith("|") and sep.endswith("|")
    assert set(sep) <= set("|:- "), f"Bad separator row {sep!r}"
    rows = []
    for row in table[2:]:
        r = row.strip()
        assert r.startswith("|") and r.endswith("|"), f"Bad row {row!r}"
        cells = [c.strip() for c in r.strip("|").split("|")]
        assert len(cells) == 3, f"Bad row {row!r}"
        rows.append(tuple(cells))
    return header, recipe, rows


def check(name, item, group, market, tech, volume, activity, qty, minutes,
          materials, check_buildable=True):
    res = run_recipe(name)
    assert res.returncode == 0, res.stderr
    header, recipe, rows = parse_block(res.stdout)
    assert header[0] == f"ITEM: {item}"
    assert header[1] == f"Group: {group}"
    assert header[2] == f"Market Group: {market}"
    assert header[3] == f"Tech Level: {tech}"
    assert header[4].startswith("Volume: ")
    assert float(header[4][len("Volume: "):]) == pytest.approx(volume)
    assert recipe == [
        f"Activity: {activity}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    if check_buildable:
        assert rows == materials
    else:
        assert [r[:2] for r in rows] == [m[:2] for m in materials]
    # Quantities are plain integers without thousands separators.
    for r in rows:
        assert r[1].isdigit(), r


def test_naga_product_ship_packaged_volume():
    check(
        "Naga",
        "Naga (4306)",
        "Ship > Attack Battlecruiser",
        "Ships > Battlecruisers > Standard Battlecruisers > Caldari",
        "Tech I",
        15000.0,
        "Manufacturing",
        1,
        250,
        [
            ("Isogen", "26000", "No"),
            ("Megacyte", "520", "No"),
            ("Mexallon", "234000", "No"),
            ("Nocxium", "10400", "No"),
            ("Pyerite", "1300000", "No"),
            ("Tritanium", "3640000", "No"),
            ("Zydrine", "2600", "No"),
        ],
    )


def test_naga_volume_two_decimals():
    res = run_recipe("Naga")
    header, _, _ = parse_block(res.stdout)
    assert header[4] == "Volume: 15000.00"


EXPECTED_BARRAGE = dict(
    item="Barrage L (12775)",
    group="Charge > Advanced Autocannon Ammo",
    market="Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
    tech="Tech II",
    volume=0.025,
    activity="Manufacturing",
    qty=5000,
    minutes=240,
    materials=[
        ("Fernite Carbide", "3000", "Yes"),
        ("Fullerides", "1200", "Yes"),
        ("Morphite", "15", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ],
)


def test_barrage_l_by_blueprint_name():
    check("Barrage L Blueprint", **EXPECTED_BARRAGE)


def test_barrage_l_by_product_name():
    check("Barrage L", **EXPECTED_BARRAGE)


def test_blueprint_and_product_produce_same_block():
    a = parse_block(run_recipe("Barrage L Blueprint").stdout)
    b = parse_block(run_recipe("Barrage L").stdout)
    assert a == b


def test_fernite_carbide_reaction():
    check(
        "Fernite Carbide",
        "Fernite Carbide (16673)",
        "Material > Composite",
        "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials",
        "Tech I",
        0.01,
        "Reactions",
        10000,
        180,
        [
            ("Ceramic Powder", "100", "Yes"),
            ("Fernite Alloy", "100", "Yes"),
            ("Hydrogen Fuel Block", "5", "Yes"),
        ],
    )


def test_fernite_carbide_by_reaction_formula_name():
    res = run_recipe("Fernite Carbide Reaction Formula")
    assert res.returncode == 0, res.stderr
    header, recipe, _ = parse_block(res.stdout)
    assert header[0] == "ITEM: Fernite Carbide (16673)"
    assert recipe[0] == "Activity: Reactions"


def test_tech_iii_strategic_cruiser():
    check(
        "Legion",
        "Legion (29986)",
        "Ship > Strategic Cruiser",
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Amarr",
        "Tech III",
        5000.0,  # packaged volume of group 'Strategic Cruiser' (not 118000)
        "Manufacturing",
        1,
        5000,
        [
            ("Electromechanical Interface Nexus", "8", "Yes"),
            ("Emergent Neurovisual Interface", "2", "Yes"),
            ("Fullerene Intercalated Sheets", "8", "Yes"),
            ("Fulleroferrocene Power Conduits", "3", "Yes"),
            ("Metallofullerene Plating", "16", "Yes"),
            ("Nanowire Composites", "21", "Yes"),
            ("Neurovisual Output Analyzer", "2", "Yes"),
            ("R.A.M.- Starship Tech", "15", "Yes"),
            ("Superconducting Radar Amplifier", "12", "Yes"),
        ],
    )


def test_run_time_rounds_up_partial_minutes():
    # Blueprint time is 75 seconds -> ceil(1.25) = 2 minutes.
    check(
        "Spatial Attunement Unit",
        "Spatial Attunement Unit (33195)",
        "Commodity > Construction Components",
        "Manufacture & Research > Components > Subsystem Components",
        "Tech I",
        1.0,
        "Manufacturing",
        1,
        2,
        [
            ("Fernite Carbide", "18", "Yes"),
            ("Hypersynaptic Fibers", "2", "Yes"),
            ("Nanotransistors", "2", "Yes"),
            ("Sylramic Fibers", "2", "Yes"),
        ],
    )


def test_market_group_none():
    check(
        "Advanced Cerebral Accelerator",
        "Advanced Cerebral Accelerator (33087)",
        "Implant > Booster",
        "None",
        "Tech I",
        1.0,
        "Manufacturing",
        1,
        10,
        [
            ("Megacyte", "8", "No"),
            ("Pure Improved Crash Booster", "13", ""),
        ],
        check_buildable=False,
    )


def test_sorting_is_case_insensitive_and_alphabetical():
    res = run_recipe("Legion")
    _, _, rows = parse_block(res.stdout)
    names = [r[0] for r in rows]
    assert names == sorted(names, key=str.lower)


def test_name_matching_is_case_sensitive():
    res = run_recipe("naga")
    assert "ITEM: Naga (4306)" not in res.stdout


def test_output_is_deterministic():
    a = run_recipe("Naga").stdout
    b = run_recipe("Naga").stdout
    assert parse_block(a) == parse_block(b)
