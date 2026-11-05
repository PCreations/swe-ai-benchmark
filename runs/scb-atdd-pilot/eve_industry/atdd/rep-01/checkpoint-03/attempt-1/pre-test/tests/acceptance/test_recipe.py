"""Acceptance tests for `python industry.py recipe <name> --sde <dir>`.

Tests exercise the CLI only, against a copy of the SDE stored in
tests/acceptance/sde.
"""
import math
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
    """Parse the canonical block which must be the last lines of stdout."""
    lines = stdout.rstrip().splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, "no 'ITEM:' line in output:\n" + stdout
    block = lines[starts[-1]:]
    header = block[:5]
    assert header[0].startswith("ITEM: ")
    assert header[1].startswith("Group: ")
    assert header[2].startswith("Market Group: ")
    assert header[3].startswith("Tech Level: ")
    assert header[4].startswith("Volume: ")
    assert block[5].strip() == "", "expected blank line after Volume"
    assert block[6] == "Recipe:"
    assert block[7].startswith("Activity: ")
    assert block[8].startswith("Output Quantity: ")
    assert block[9].startswith("Run Time: ")

    table = block[10:]
    assert len(table) >= 2, "missing materials table"
    hdr = [c.strip() for c in table[0].strip().strip("|").split("|")]
    assert hdr == ["Item", "Quantity", "Buildable"]
    sep = table[1].strip()
    assert sep.startswith("|") and sep.endswith("|")
    sep_cells = [c.strip() for c in sep.strip("|").split("|")]
    assert len(sep_cells) == 3
    for c in sep_cells:
        assert c and set(c) <= set(":-") and "-" in c, "bad separator: " + sep
    rows = []
    for line in table[2:]:
        s = line.strip()
        assert s.startswith("|") and s.endswith("|"), "bad table row: %r" % line
        cells = [c.strip() for c in s.strip("|").split("|")]
        assert len(cells) == 3, "bad table row: %r" % line
        rows.append(tuple(cells))

    return {
        "item": header[0][len("ITEM: "):].strip(),
        "group": header[1][len("Group: "):].strip(),
        "market": header[2][len("Market Group: "):].strip(),
        "tech": header[3][len("Tech Level: "):].strip(),
        "volume": header[4][len("Volume: "):].strip(),
        "activity": block[7][len("Activity: "):].strip(),
        "output_qty": block[8][len("Output Quantity: "):].strip(),
        "run_time": block[9][len("Run Time: "):].strip(),
        "rows": rows,
    }


CASES = {
    "Naga": dict(
        item="Naga (4306)",
        group="Ship > Attack Battlecruiser",
        market="Ships > Battlecruisers > Standard Battlecruisers > Caldari",
        tech="Tech I",
        volume=15000.0,
        activity="Manufacturing",
        output_qty="1",
        run_time="250",
        rows=[
            ("Isogen", "26000", "No"),
            ("Megacyte", "520", "No"),
            ("Mexallon", "234000", "No"),
            ("Nocxium", "10400", "No"),
            ("Pyerite", "1300000", "No"),
            ("Tritanium", "3640000", "No"),
            ("Zydrine", "2600", "No"),
        ],
    ),
    "Barrage L Blueprint": dict(
        item="Barrage L (12775)",
        group="Charge > Advanced Autocannon Ammo",
        market="Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
        tech="Tech II",
        volume=0.025,
        activity="Manufacturing",
        output_qty="5000",
        run_time="240",
        rows=[
            ("Fernite Carbide", "3000", "Yes"),
            ("Fullerides", "1200", "Yes"),
            ("Morphite", "15", "No"),
            ("R.A.M.- Ammunition Tech", "1", "Yes"),
        ],
    ),
    "Fernite Carbide": dict(
        item="Fernite Carbide (16673)",
        group="Material > Composite",
        market="Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials",
        tech="Tech I",
        volume=0.01,
        activity="Reactions",
        output_qty="10000",
        run_time="180",
        rows=[
            ("Ceramic Powder", "100", "Yes"),
            ("Fernite Alloy", "100", "Yes"),
            ("Hydrogen Fuel Block", "5", "Yes"),
        ],
    ),
    # Tech III ship; packaged volume from ship_volumes.yaml (Strategic Cruiser)
    "Loki": dict(
        item="Loki (29990)",
        group="Ship > Strategic Cruiser",
        market="Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Minmatar",
        tech="Tech III",
        volume=5000.0,
        activity="Manufacturing",
        output_qty="1",
        run_time="5000",
        rows=[
            ("Electromechanical Interface Nexus", "8", "Yes"),
            ("Emergent Neurovisual Interface", "2", "Yes"),
            ("Fullerene Intercalated Sheets", "8", "Yes"),
            ("Fulleroferrocene Power Conduits", "3", "Yes"),
            ("Metallofullerene Plating", "16", "Yes"),
            ("Nanowire Composites", "21", "Yes"),
            ("Neurovisual Output Analyzer", "2", "Yes"),
            ("R.A.M.- Starship Tech", "15", "Yes"),
            ("Superconducting Ladar Amplifier", "12", "Yes"),
        ],
    ),
    # Blueprint lookup for a blueprint that is itself an invention product
    "Tengu Blueprint": dict(
        item="Tengu (29984)",
        group="Ship > Strategic Cruiser",
        market="Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Caldari",
        tech="Tech III",
        volume=5000.0,
        activity="Manufacturing",
        output_qty="1",
        run_time="5000",
        rows=[
            ("Electromechanical Interface Nexus", "8", "Yes"),
            ("Emergent Neurovisual Interface", "2", "Yes"),
            ("Fullerene Intercalated Sheets", "8", "Yes"),
            ("Fulleroferrocene Power Conduits", "3", "Yes"),
            ("Metallofullerene Plating", "16", "Yes"),
            ("Nanowire Composites", "21", "Yes"),
            ("Neurovisual Output Analyzer", "2", "Yes"),
            ("R.A.M.- Starship Tech", "15", "Yes"),
            ("Superconducting Gravimetric Amplifier", "12", "Yes"),
        ],
    ),
    # Tech II capital ship: packaged volume (Jump Freighter), mixed buildable,
    # a ship as a material
    "Ark": dict(
        item="Ark (28850)",
        group="Ship > Jump Freighter",
        market="Ships > Capital Ships > Jump Freighters > Amarr",
        tech="Tech II",
        volume=1300000.0,
        activity="Manufacturing",
        output_qty="1",
        run_time="60000",
        rows=[
            ("Capital Antimatter Reactor Unit", "777", "Yes"),
            ("Capital Fusion Thruster", "633", "Yes"),
            ("Capital Jump Drive", "30", "Yes"),
            ("Capital Linear Shield Emitter", "674", "Yes"),
            ("Capital Nanoelectrical Microprocessor", "1056", "Yes"),
            ("Capital Radar Sensor Cluster", "665", "Yes"),
            ("Capital Tesseract Capacitor Unit", "1056", "Yes"),
            ("Capital Tungsten Carbide Armor Plate", "1520", "Yes"),
            ("Construction Blocks", "2250", "No"),
            ("Morphite", "3750", "No"),
            ("Providence", "1", "Yes"),
            ("R.A.M.- Starship Tech", "60", "Yes"),
        ],
    ),
    # Run time 2500s -> 41.67 min, must round up to 42; no meta type -> Tech I
    "R.A.M.- Ammunition Tech": dict(
        item="R.A.M.- Ammunition Tech (11476)",
        group="Commodity > Tool",
        market="Manufacture & Research > Components > R.A.M.",
        tech="Tech I",
        volume=0.04,
        activity="Manufacturing",
        output_qty="100",
        run_time="42",
        rows=[
            ("Isogen", "82", "No"),
            ("Mexallon", "222", "No"),
            ("Nocxium", "36", "No"),
            ("Pyerite", "444", "No"),
            ("Tritanium", "556", "No"),
        ],
    ),
    "Nanite Repair Paste": dict(
        item="Nanite Repair Paste (28668)",
        group="Charge > Nanite Repair Paste",
        market="Ammunition & Charges > Nanite Repair Paste",
        tech="Tech I",
        volume=0.01,
        activity="Manufacturing",
        output_qty="10",
        run_time="5",
        rows=[
            ("Data Chips", "1", "No"),
            ("Gel-Matrix Biopaste", "1", "No"),
            ("Nanites", "4", "No"),
        ],
    ),
}


@pytest.fixture(scope="module")
def results():
    cache = {}

    def get(name):
        if name not in cache:
            proc = run_recipe(name)
            assert proc.returncode == 0, "exit %d\nstdout:\n%s\nstderr:\n%s" % (
                proc.returncode, proc.stdout, proc.stderr)
            cache[name] = parse_block(proc.stdout)
        return cache[name]

    return get


@pytest.mark.parametrize("name", list(CASES))
def test_header(results, name):
    exp = CASES[name]
    got = results(name)
    assert got["item"] == exp["item"]
    assert got["group"] == exp["group"]
    assert got["market"] == exp["market"]
    assert got["tech"] == exp["tech"]


@pytest.mark.parametrize("name", list(CASES))
def test_volume(results, name):
    got = results(name)
    assert math.isclose(float(got["volume"]), CASES[name]["volume"], rel_tol=1e-9)


@pytest.mark.parametrize("name", list(CASES))
def test_recipe_summary(results, name):
    exp = CASES[name]
    got = results(name)
    assert got["activity"] == exp["activity"]
    assert got["output_qty"] == exp["output_qty"]
    assert got["run_time"] == exp["run_time"]


@pytest.mark.parametrize("name", list(CASES))
def test_materials_table(results, name):
    got = results(name)
    assert got["rows"] == CASES[name]["rows"]


def test_product_and_blueprint_give_same_block(results):
    assert results("Barrage L") == results("Barrage L Blueprint")


def test_block_is_last_output(results):
    proc = run_recipe("Naga")
    assert proc.returncode == 0
    last = proc.stdout.rstrip().splitlines()[-1].strip()
    assert last.startswith("|") and "Zydrine" in last


def test_name_matching_is_case_sensitive():
    proc = run_recipe("naga")
    assert "ITEM: Naga (4306)" not in proc.stdout
