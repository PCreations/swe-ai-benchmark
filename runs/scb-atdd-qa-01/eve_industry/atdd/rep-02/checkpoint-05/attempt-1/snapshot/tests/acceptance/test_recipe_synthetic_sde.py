"""Acceptance tests for `industry.py recipe` against a small synthetic SDE
covering edge cases (rounding, missing market group, tech level defaults,
sorting, buildability, packaged ship volume)."""
import pytest

from helpers import build_sde, parse_block, run_cli, type_row


@pytest.fixture
def sde(tmp_path):
    tables = {
        "invCategories": [
            [4, "Material", "None", 1],
            [6, "Ship", "None", 1],
            [9, "Blueprint", "None", 1],
            [17, "Commodity", "None", 1],
            [24, "Reaction", "None", 1],
            [32, "Subsystem", "None", 1],
        ],
        "invGroups": [
            [100, 6, "Frigate", "None", 0, 0, 0, 0, 1],
            [200, 4, "Mineral", "None", 0, 0, 0, 0, 1],
            [300, 9, "Frigate Blueprint", "None", 0, 0, 0, 0, 1],
            [310, 9, "Misc Blueprint", "None", 0, 0, 0, 0, 1],
            [320, 24, "Test Reactions", "None", 0, 0, 0, 0, 1],
            [400, 17, "Widget", "None", 0, 0, 0, 0, 1],
            [500, 32, "Offensive Systems", "None", 0, 0, 0, 0, 1],
        ],
        "invMarketGroups": [
            [1, "None", "Root Things", "", "None", 0],
            [2, 1, "Middle Things", "", "None", 0],
            [3, 2, "Leaf Things", "", "None", 1],
        ],
        "invTypes": [
            type_row(1000, 100, "Testship", "27289.0000000000", market=3),
            type_row(1001, 300, "Testship Blueprint", "0.0100000000"),
            type_row(2000, 200, "zeta Ore", "0.1000000000", market=3),
            type_row(2001, 200, "Alpha Mineral", "0.0100000000", market=3),
            type_row(2002, 400, "beta part", "1.0000000000", market=3),
            type_row(2003, 200, "Gamma Thing", "0.0100000000", market=3),
            type_row(2004, 400, "Datacore X", "0.1000000000", market=3),
            type_row(2101, 310, "Alpha Mineral Blueprint", "0.0100000000",
                     published=0),
            type_row(2102, 310, "beta part Blueprint", "0.0100000000"),
            type_row(2103, 320, "Gamma Thing Reaction Formula", "0.0100000000"),
            type_row(3000, 400, "Plain Widget", "1.5000000000"),
            type_row(3001, 310, "Plain Widget Blueprint", "0.0100000000"),
            type_row(4000, 500, "Strat Sub", "40.0000000000", market=3),
            type_row(4001, 310, "Strat Sub Blueprint", "0.0100000000"),
            type_row(5000, 200, "Reacted Goo", "0.0500000000", market=3),
            type_row(5001, 320, "Reacted Goo Reaction Formula", "0.0100000000"),
        ],
        "invMetaTypes": [
            [1000, "None", 1],
            [4000, "None", 14],
        ],
        "industryActivity": [
            [1001, 1, 3601],
            [1001, 3, 99999],
            [1001, 8, 77777],
            [2101, 1, 60],
            [2102, 1, 60],
            [2103, 11, 3600],
            [3001, 1, 60],
            [4001, 1, 120],
            [5001, 11, 90],
        ],
        "industryActivityProducts": [
            [1001, 1, 1000, 1],
            [2101, 1, 2001, 1],
            [2102, 1, 2002, 1],
            [2103, 11, 2003, 200],
            [3001, 1, 3000, 7],
            [4001, 1, 4000, 1],
            [5001, 11, 5000, 300],
        ],
        "industryActivityMaterials": [
            [1001, 1, 2000, 10],
            [1001, 1, 2001, 20],
            [1001, 1, 2002, 3],
            [1001, 1, 2003, 40],
            [1001, 8, 2004, 8],
            [3001, 1, 2001, 1234567],
            [4001, 1, 2002, 5],
            [5001, 11, 2003, 100],
            [5001, 11, 2000, 50],
        ],
    }
    return build_sde(tmp_path / "sde", tables, {"Frigate": 2500.0,
                                                "Cruiser": 10000.0})


def _recipe(name, sde):
    proc = run_cli("recipe", name, sde=sde)
    assert proc.returncode == 0, proc.stderr
    return parse_block(proc.stdout)


def test_ship_block_header(sde):
    b = _recipe("Testship", sde)
    assert b["item"] == "Testship (1000)"
    assert b["group"] == "Ship > Frigate"
    assert b["market"] == "Root Things > Middle Things > Leaf Things"
    assert b["tech"] == "Tech I"


def test_ship_uses_packaged_volume(sde):
    b = _recipe("Testship", sde)
    assert float(b["volume"]) == pytest.approx(2500.0)


def test_run_time_rounded_up_to_minutes(sde):
    b = _recipe("Testship", sde)
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"
    assert b["run_time"] == "61"  # 3601 s -> ceil(60.02) = 61


def test_materials_sorted_case_insensitive_and_only_this_activity(sde):
    b = _recipe("Testship", sde)
    names = [r[0] for r in b["rows"]]
    assert names == ["Alpha Mineral", "beta part", "Gamma Thing", "zeta Ore"]
    # invention material must not leak into the manufacturing recipe
    assert "Datacore X" not in names


def test_buildable_flags(sde):
    b = _recipe("Testship", sde)
    assert b["rows"] == [
        # only producible by an unpublished blueprint -> not buildable
        ("Alpha Mineral", "20", "No"),
        ("beta part", "3", "Yes"),       # manufacturing product
        ("Gamma Thing", "40", "Yes"),    # reaction product
        ("zeta Ore", "10", "No"),
    ]


def test_blueprint_name_gives_same_block(sde):
    assert _recipe("Testship Blueprint", sde) == _recipe("Testship", sde)


def test_missing_market_group_and_default_tech_level(sde):
    b = _recipe("Plain Widget", sde)
    assert b["item"] == "Plain Widget (3000)"
    assert b["group"] == "Commodity > Widget"
    assert b["market"] == "None"
    assert b["tech"] == "Tech I"
    assert float(b["volume"]) == pytest.approx(1.5)


def test_output_quantity_and_no_thousands_separator(sde):
    b = _recipe("Plain Widget", sde)
    assert b["output_qty"] == "7"
    assert b["run_time"] == "1"
    assert b["rows"] == [("Alpha Mineral", "1234567", "No")]


def test_tech_three(sde):
    b = _recipe("Strat Sub", sde)
    assert b["tech"] == "Tech III"
    assert b["group"] == "Subsystem > Offensive Systems"
    assert b["run_time"] == "2"


def test_reaction_activity_via_formula_name(sde):
    b = _recipe("Reacted Goo Reaction Formula", sde)
    assert b["item"] == "Reacted Goo (5000)"
    assert b["activity"] == "Reactions"
    assert b["output_qty"] == "300"
    assert b["run_time"] == "2"  # 90 s -> 2 min
    assert b["rows"] == [
        ("Gamma Thing", "100", "Yes"),
        ("zeta Ore", "50", "No"),
    ]


def test_block_is_last_in_output(sde):
    proc = run_cli("recipe", "Plain Widget", sde=sde)
    assert proc.returncode == 0, proc.stderr
    last = proc.stdout.rstrip("\n").split("\n")[-1].strip()
    assert last.startswith("| Alpha Mineral") and last.endswith("|")
