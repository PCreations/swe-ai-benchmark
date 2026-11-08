import re

import pytest

EXPECTED_ORDER = [
    "ITEM", "Group", "Market Group", "Tech Level", "Volume",
    "Recipe", "Activity", "Output Quantity", "Run Time",
]

CASES = {
    "Naga": {
        "ITEM": "Naga (4306)",
        "Group": "Ship > Attack Battlecruiser",
        "Market Group": "Ships > Battlecruisers > Standard Battlecruisers > Caldari",
        "Tech Level": "Tech I",
        "Volume": 15000.0,
        "Activity": "Manufacturing",
        "Output Quantity": "1",
        "Run Time": "250",
        "rows": [
            ["Isogen", "26000", "No"],
            ["Megacyte", "520", "No"],
            ["Mexallon", "234000", "No"],
            ["Nocxium", "10400", "No"],
            ["Pyerite", "1300000", "No"],
            ["Tritanium", "3640000", "No"],
            ["Zydrine", "2600", "No"],
        ],
    },
    "Barrage L": {
        "ITEM": "Barrage L (12775)",
        "Group": "Charge > Advanced Autocannon Ammo",
        "Market Group": "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
        "Tech Level": "Tech II",
        "Volume": 0.025,
        "Activity": "Manufacturing",
        "Output Quantity": "5000",
        "Run Time": "240",
        "rows": [
            ["Fernite Carbide", "3000", "Yes"],
            ["Fullerides", "1200", "Yes"],
            ["Morphite", "15", "No"],
            ["R.A.M.- Ammunition Tech", "1", "Yes"],
        ],
    },
    "Fernite Carbide": {
        "ITEM": "Fernite Carbide (16673)",
        "Group": "Material > Composite",
        "Market Group": "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials",
        "Tech Level": "Tech I",
        "Volume": 0.01,
        "Activity": "Reactions",
        "Output Quantity": "10000",
        "Run Time": "180",
        "rows": [
            ["Ceramic Powder", "100", "Yes"],
            ["Fernite Alloy", "100", "Yes"],
            ["Hydrogen Fuel Block", "5", "Yes"],
        ],
    },
    "Tengu": {
        "ITEM": "Tengu (29984)",
        "Group": "Ship > Strategic Cruiser",
        "Market Group": "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Caldari",
        "Tech Level": "Tech III",
        "Volume": 5000.0,
        "Activity": "Manufacturing",
        "Output Quantity": "1",
        "Run Time": "5000",
        "rows": [
            ["Electromechanical Interface Nexus", "8", "Yes"],
            ["Emergent Neurovisual Interface", "2", "Yes"],
            ["Fullerene Intercalated Sheets", "8", "Yes"],
            ["Fulleroferrocene Power Conduits", "3", "Yes"],
            ["Metallofullerene Plating", "16", "Yes"],
            ["Nanowire Composites", "21", "Yes"],
            ["Neurovisual Output Analyzer", "2", "Yes"],
            ["R.A.M.- Starship Tech", "15", "Yes"],
            ["Superconducting Gravimetric Amplifier", "12", "Yes"],
        ],
    },
    "R.A.M.- Ammunition Tech": {
        "ITEM": "R.A.M.- Ammunition Tech (11476)",
        "Group": "Commodity > Tool",
        "Market Group": "Manufacture & Research > Components > R.A.M.",
        "Tech Level": "Tech I",
        "Volume": 0.04,
        "Activity": "Manufacturing",
        "Output Quantity": "100",
        # 2500 seconds = 41.67 minutes -> rounded up
        "Run Time": "42",
        "rows": [
            ["Isogen", "82", "No"],
            ["Mexallon", "222", "No"],
            ["Nocxium", "36", "No"],
            ["Pyerite", "444", "No"],
            ["Tritanium", "556", "No"],
        ],
    },
    "Advanced Cerebral Accelerator": {
        # An unpublished type shares this name; only the published one counts.
        "ITEM": "Advanced Cerebral Accelerator (33087)",
        "Group": "Implant > Booster",
        "Market Group": "None",
        "Tech Level": "Tech I",
        "Volume": 1.0,
        "Activity": "Manufacturing",
        "Output Quantity": "1",
        "Run Time": "10",
        "rows": [
            ["Megacyte", "8", "No"],
            ["Pure Improved Crash Booster", "13", "Yes"],
        ],
    },
}

QUERIES = [
    ("Naga", "Naga"),
    ("Naga Blueprint", "Naga"),
    ("Barrage L Blueprint", "Barrage L"),
    ("Barrage L", "Barrage L"),
    ("Fernite Carbide", "Fernite Carbide"),
    ("Fernite Carbide Reaction Formula", "Fernite Carbide"),
    ("Tengu", "Tengu"),
    ("R.A.M.- Ammunition Tech", "R.A.M.- Ammunition Tech"),
    ("Advanced Cerebral Accelerator", "Advanced Cerebral Accelerator"),
]


@pytest.mark.parametrize("query,product", QUERIES, ids=[q for q, _ in QUERIES])
def test_recipe_block(recipe, query, product):
    exp = CASES[product]
    block = recipe(query)
    h = block["header"]

    # Order of labelled lines
    keys = [k for k in h.keys()]
    assert keys == EXPECTED_ORDER, f"labels/order mismatch: {keys}"
    assert h["Recipe"] == ""

    for key in ["ITEM", "Group", "Market Group", "Tech Level", "Activity",
                "Output Quantity", "Run Time"]:
        assert h[key] == exp[key], f"{key}: {h[key]!r} != {exp[key]!r}"

    assert re.fullmatch(r"\d+(\.\d+)?", h["Volume"]), h["Volume"]
    assert float(h["Volume"]) == pytest.approx(exp["Volume"])

    assert block["table_head"] == ["Item", "Quantity", "Buildable"]
    assert all(re.fullmatch(r":?-+:?", c) for c in block["table_sep"]), block["table_sep"]
    assert len(block["table_sep"]) == 3
    assert block["rows"] == exp["rows"]


def test_blank_line_before_recipe(recipe):
    block = recipe("Naga")
    lines = [l.strip() for l in block["lines"]]
    idx = lines.index("Recipe:")
    assert lines[idx - 1] == ""
    assert lines[idx - 2].startswith("Volume:")
    assert lines[0].startswith("ITEM:")


def test_materials_sorted_case_insensitive(recipe):
    for name in ["Tengu", "Barrage L Blueprint", "Naga"]:
        rows = recipe(name)["rows"]
        names = [r[0] for r in rows]
        assert names == sorted(names, key=str.lower)
        for r in rows:
            assert re.fullmatch(r"\d+", r[1]), r
            assert r[2] in ("Yes", "No")


def test_output_is_deterministic(recipe):
    a = recipe("Barrage L Blueprint")
    b = recipe("Barrage L Blueprint")
    assert a == b
