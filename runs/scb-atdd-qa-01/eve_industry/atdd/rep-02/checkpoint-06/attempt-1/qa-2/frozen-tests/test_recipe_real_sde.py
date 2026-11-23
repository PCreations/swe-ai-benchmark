"""Acceptance tests for `industry.py recipe` against the real SDE copy."""
import pytest

from helpers import parse_block, run_cli


def _recipe(name):
    proc = run_cli("recipe", name)
    assert proc.returncode == 0, proc.stderr
    return parse_block(proc.stdout)


def test_naga_ship_product():
    b = _recipe("Naga")
    assert b["item"] == "Naga (4306)"
    assert b["group"] == "Ship > Attack Battlecruiser"
    assert b["market"] == "Ships > Battlecruisers > Standard Battlecruisers > Caldari"
    assert b["tech"] == "Tech I"
    # Packaged ship volume from ship_volumes.yaml, not invTypes.volume
    assert float(b["volume"]) == pytest.approx(15000.0)
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "1"
    assert b["run_time"] == "250"
    assert b["rows"] == [
        ("Isogen", "26000", "No"),
        ("Megacyte", "520", "No"),
        ("Mexallon", "234000", "No"),
        ("Nocxium", "10400", "No"),
        ("Pyerite", "1300000", "No"),
        ("Tritanium", "3640000", "No"),
        ("Zydrine", "2600", "No"),
    ]


def test_blueprint_name_resolves_to_product():
    b = _recipe("Barrage L Blueprint")
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert b["tech"] == "Tech II"
    assert float(b["volume"]) == pytest.approx(0.025)
    assert b["activity"] == "Manufacturing"
    assert b["output_qty"] == "5000"
    assert b["run_time"] == "240"
    assert b["rows"] == [
        ("Fernite Carbide", "3000", "Yes"),
        ("Fullerides", "1200", "Yes"),
        ("Morphite", "15", "No"),
        ("R.A.M.- Ammunition Tech", "1", "Yes"),
    ]


def test_product_name_and_blueprint_name_give_same_block():
    a = _recipe("Barrage L")
    b = _recipe("Barrage L Blueprint")
    assert a == b


def test_reaction_product():
    b = _recipe("Fernite Carbide")
    assert b["item"] == "Fernite Carbide (16673)"
    assert b["group"] == "Material > Composite"
    assert b["market"] == (
        "Manufacture & Research > Materials > Reaction Materials > "
        "Advanced Moon Materials"
    )
    assert b["tech"] == "Tech I"
    assert float(b["volume"]) == pytest.approx(0.01)
    assert b["activity"] == "Reactions"
    assert b["output_qty"] == "10000"
    assert b["run_time"] == "180"
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


def test_output_is_deterministic():
    p1 = run_cli("recipe", "Naga")
    p2 = run_cli("recipe", "Naga")
    assert p1.returncode == 0 and p2.returncode == 0
    assert p1.stdout == p2.stdout


def test_name_matching_is_case_sensitive():
    proc = run_cli("recipe", "naga")
    assert "ITEM: Naga (4306)" not in proc.stdout
