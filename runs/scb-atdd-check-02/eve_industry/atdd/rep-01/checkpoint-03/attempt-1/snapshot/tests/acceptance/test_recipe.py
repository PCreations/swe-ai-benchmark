import pytest

from conftest import parse_block, run_recipe


def _vol(s):
    return float(s.strip())


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

NAGA_MATERIALS = [
    ("Isogen", "26000", "No"),
    ("Megacyte", "520", "No"),
    ("Mexallon", "234000", "No"),
    ("Nocxium", "10400", "No"),
    ("Pyerite", "1300000", "No"),
    ("Tritanium", "3640000", "No"),
    ("Zydrine", "2600", "No"),
]


def test_naga_product(recipe):
    r = recipe("Naga")
    assert r["name"] == "Naga"
    assert r["type_id"] == 4306
    assert r["group"] == "Ship > Attack Battlecruiser"
    assert r["market_group"] == "Ships > Battlecruisers > Standard Battlecruisers > Caldari"
    assert r["tech_level"] == "Tech I"
    assert _vol(r["volume"]) == pytest.approx(15000.0)
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "1"
    assert r["run_time"] == "250"
    assert r["materials"] == NAGA_MATERIALS


def test_naga_by_blueprint_name_gives_same_block(recipe):
    assert recipe("Naga Blueprint") == recipe("Naga")


BARRAGE_MATERIALS = [
    ("Fernite Carbide", "3000", "Yes"),
    ("Fullerides", "1200", "Yes"),
    ("Morphite", "15", "No"),
    ("R.A.M.- Ammunition Tech", "1", "Yes"),
]


def test_barrage_l_blueprint(recipe):
    r = recipe("Barrage L Blueprint")
    assert r["name"] == "Barrage L"
    assert r["type_id"] == 12775
    assert r["group"] == "Charge > Advanced Autocannon Ammo"
    assert r["market_group"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert r["tech_level"] == "Tech II"
    assert _vol(r["volume"]) == pytest.approx(0.025)
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "5000"
    assert r["run_time"] == "240"
    assert r["materials"] == BARRAGE_MATERIALS


def test_barrage_l_product_name_same_as_blueprint(recipe):
    assert recipe("Barrage L") == recipe("Barrage L Blueprint")


FERNITE_MATERIALS = [
    ("Ceramic Powder", "100", "Yes"),
    ("Fernite Alloy", "100", "Yes"),
    ("Hydrogen Fuel Block", "5", "Yes"),
]


def test_fernite_carbide_reaction(recipe):
    r = recipe("Fernite Carbide")
    assert r["name"] == "Fernite Carbide"
    assert r["type_id"] == 16673
    assert r["group"] == "Material > Composite"
    assert r["market_group"] == (
        "Manufacture & Research > Materials > Reaction Materials > Advanced Moon Materials"
    )
    assert r["tech_level"] == "Tech I"
    assert _vol(r["volume"]) == pytest.approx(0.01)
    assert r["activity"] == "Reactions"
    assert r["output_quantity"] == "10000"
    assert r["run_time"] == "180"
    assert r["materials"] == FERNITE_MATERIALS


def test_fernite_carbide_reaction_formula_name(recipe):
    assert recipe("Fernite Carbide Reaction Formula") == recipe("Fernite Carbide")


# ---------------------------------------------------------------------------
# Additional behaviors derived from the spec
# ---------------------------------------------------------------------------


def test_tech_iii_ship_with_packaged_volume(recipe):
    r = recipe("Loki")
    assert r["name"] == "Loki"
    assert r["type_id"] == 29990
    assert r["group"] == "Ship > Strategic Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Minmatar"
    )
    assert r["tech_level"] == "Tech III"
    # Packaged volume from ship_volumes.yaml, not invTypes (80000)
    assert _vol(r["volume"]) == pytest.approx(5000.0)
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "1"
    assert r["run_time"] == "5000"
    assert r["materials"] == [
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


def test_ship_blueprint_uses_packaged_volume(recipe):
    r = recipe("Rifter Blueprint")
    assert r["name"] == "Rifter"
    assert r["type_id"] == 587
    assert r["group"] == "Ship > Frigate"
    assert r["market_group"] == "Ships > Frigates > Standard Frigates > Minmatar"
    assert r["tech_level"] == "Tech I"
    assert _vol(r["volume"]) == pytest.approx(2500.0)
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "1"
    assert r["run_time"] == "100"
    assert r["materials"] == [
        ("Isogen", "500", "No"),
        ("Mexallon", "2500", "No"),
        ("Pyerite", "6000", "No"),
        ("Tritanium", "32000", "No"),
    ]


def test_run_time_rounded_up_to_whole_minutes(recipe):
    # Plasma Thruster blueprint takes 150 seconds -> 2.5 minutes -> 3
    r = recipe("Plasma Thruster")
    assert r["type_id"] == 11530
    assert r["group"] == "Commodity > Construction Components"
    assert r["market_group"] == (
        "Manufacture & Research > Components > Advanced Components > Minmatar"
    )
    assert r["tech_level"] == "Tech I"
    assert _vol(r["volume"]) == pytest.approx(1.0)
    assert r["run_time"] == "3"
    assert r["materials"] == [
        ("Fernite Carbide", "13", "Yes"),
        ("Ferrogel", "1", "Yes"),
        ("Phenolic Composites", "3", "Yes"),
    ]


def test_market_group_none_when_missing(recipe):
    r = recipe("Cryptic Data Interface")
    assert r["name"] == "Cryptic Data Interface"
    assert r["type_id"] == 25553
    assert r["group"] == "Commodity > Data Interfaces"
    assert r["market_group"] == "None"
    assert r["tech_level"] == "Tech I"
    assert _vol(r["volume"]) == pytest.approx(1.0)
    assert r["activity"] == "Manufacturing"
    assert r["output_quantity"] == "1"
    assert r["run_time"] == "1200"
    assert r["materials"] == [
        ("Construction Alloy", "2", "No"),
        ("Data Processor", "1", "No"),
        ("Electric Conduit", "18", "No"),
        ("Energy Cells", "6", "No"),
        ("Mechanic Parts", "11", "No"),
    ]


def test_published_type_chosen_over_unpublished_duplicate_name(recipe):
    # Two types share this name; only the published one (33087) is valid.
    r = recipe("Advanced Cerebral Accelerator")
    assert r["type_id"] == 33087
    assert r["activity"] == "Manufacturing"


def test_output_is_deterministic_across_runs():
    a = run_recipe("Naga")
    b = run_recipe("Naga")
    assert a.returncode == 0
    assert a.stdout == b.stdout


@pytest.mark.parametrize("name", ["naga", "NAGA", "Naga ", "barrage l blueprint"])
def test_name_matching_is_exact_and_case_sensitive(name):
    proc = run_recipe(name)
    if proc.returncode == 0:
        # Must not have resolved to an item block.
        with pytest.raises(AssertionError):
            parse_block(proc.stdout)
