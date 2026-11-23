"""Acceptance tests for `industry.py invention` against the real SDE copy."""
import pytest

from helpers import run_cli
from invention_helpers import DECRYPTOR_ORDER, parse_invention

T2_HEADER = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADER = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]


def _invention(*args):
    proc = run_cli("invention", *args)
    assert proc.returncode == 0, proc.stderr
    return parse_invention(proc.stdout)


BARRAGE_SKILL5 = [
    ("None", "49.58", "10", "2", "4"),
    ("Accelerant Decryptor", "59.50", "11", "4", "14"),
    ("Attainment Decryptor", "89.25", "14", "1", "8"),
    ("Augmentation Decryptor", "29.75", "19", "0", "6"),
    ("Optimized Attainment Decryptor", "94.21", "12", "3", "2"),
    ("Optimized Augmentation Decryptor", "44.63", "17", "4", "4"),
    ("Parity Decryptor", "74.38", "13", "3", "2"),
    ("Process Decryptor", "54.54", "10", "5", "10"),
    ("Symmetry Decryptor", "49.58", "12", "3", "12"),
]

BARRAGE_SKILL3 = [
    ("None", "43.35", "10", "2", "4"),
    ("Accelerant Decryptor", "52.02", "11", "4", "14"),
    ("Attainment Decryptor", "78.03", "14", "1", "8"),
    ("Augmentation Decryptor", "26.01", "19", "0", "6"),
    ("Optimized Attainment Decryptor", "82.37", "12", "3", "2"),
    ("Optimized Augmentation Decryptor", "39.02", "17", "4", "4"),
    ("Parity Decryptor", "65.03", "13", "3", "2"),
    ("Process Decryptor", "47.69", "10", "5", "10"),
    ("Symmetry Decryptor", "43.35", "12", "3", "12"),
]


def _check_barrage_header(b):
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large")
    assert b["tech"] == "Tech II"
    assert b["base"] == "Nuclear L Blueprint (896)"
    assert b["datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Nuclear Physics")
    assert b["per_run"] == "1"
    assert b["skills"] == (
        "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics")
    assert b["time"] == "1135"
    assert b["header"] == T2_HEADER


def test_barrage_l_skill_5():
    b = _invention("Barrage L", "--skill", "5")
    _check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL5


def test_barrage_l_skill_3():
    b = _invention("Barrage L", "--skill", "3")
    _check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL3


def test_default_skill_is_5():
    b = _invention("Barrage L")
    _check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL5


def test_blueprint_name_resolves_to_product():
    a = _invention("Barrage L Blueprint", "--skill", "5")
    b = _invention("Barrage L", "--skill", "5")
    assert a == b


def test_skill_option_before_name():
    proc = run_cli("invention", "--skill", "3", "Barrage L")
    assert proc.returncode == 0, proc.stderr
    assert parse_invention(proc.stdout)["rows"] == BARRAGE_SKILL3


def test_sabre_ship_tech2():
    b = _invention("Sabre", "--skill", "4")
    assert b["item"] == "Sabre (22456)"
    assert b["tech"] == "Tech II"
    assert b["group"] == "Ship > Interdictor"
    assert b["base"] == "Thrasher Blueprint (16243)"
    assert b["datacores"] == (
        "Datacore - High Energy Physics, Datacore - Minmatar Starship Engineering")
    assert b["per_run"] == "4"
    assert b["skills"] == ("High Energy Physics, Minmatar Encryption Methods, "
                           "Minmatar Starship Engineering")
    assert b["time"] == "1600"
    assert b["header"] == T2_HEADER
    assert [r[0] for r in b["rows"]] == DECRYPTOR_ORDER
    # base 0.30 * (1 + 8/30 + 4/40)
    none = b["rows"][0]
    assert none[1:] == ("41.00", "1", "2", "4")
    by_name = {r[0]: r for r in b["rows"]}
    assert by_name["Attainment Decryptor"][1:] == ("73.80", "5", "1", "8")
    assert by_name["Augmentation Decryptor"][1:] == ("24.60", "10", "0", "6")


PROTEUS_ROWS = [
    ("Intact Hull Section", "None", "37.92", "20", "2", "4"),
    ("Intact Hull Section", "Accelerant Decryptor", "45.50", "21", "4", "14"),
    ("Intact Hull Section", "Attainment Decryptor", "68.25", "24", "1", "8"),
    ("Intact Hull Section", "Augmentation Decryptor", "22.75", "29", "0", "6"),
    ("Intact Hull Section", "Optimized Attainment Decryptor", "72.04", "22", "3", "2"),
    ("Intact Hull Section", "Optimized Augmentation Decryptor", "34.13", "27", "4", "4"),
    ("Intact Hull Section", "Parity Decryptor", "56.88", "23", "3", "2"),
    ("Intact Hull Section", "Process Decryptor", "41.71", "20", "5", "10"),
    ("Intact Hull Section", "Symmetry Decryptor", "37.92", "22", "3", "12"),
    ("Malfunctioning Hull Section", "None", "30.63", "10", "2", "4"),
    ("Malfunctioning Hull Section", "Accelerant Decryptor", "36.75", "11", "4", "14"),
    ("Malfunctioning Hull Section", "Attainment Decryptor", "55.12", "14", "1", "8"),
    ("Malfunctioning Hull Section", "Augmentation Decryptor", "18.38", "19", "0", "6"),
    ("Malfunctioning Hull Section", "Optimized Attainment Decryptor", "58.19", "12", "3", "2"),
    ("Malfunctioning Hull Section", "Optimized Augmentation Decryptor", "27.56", "17", "4", "4"),
    ("Malfunctioning Hull Section", "Parity Decryptor", "45.94", "13", "3", "2"),
    ("Malfunctioning Hull Section", "Process Decryptor", "33.69", "10", "5", "10"),
    ("Malfunctioning Hull Section", "Symmetry Decryptor", "30.63", "12", "3", "12"),
    ("Wrecked Hull Section", "None", "20.42", "3", "2", "4"),
    ("Wrecked Hull Section", "Accelerant Decryptor", "24.50", "4", "4", "14"),
    ("Wrecked Hull Section", "Attainment Decryptor", "36.75", "7", "1", "8"),
    ("Wrecked Hull Section", "Augmentation Decryptor", "12.25", "12", "0", "6"),
    ("Wrecked Hull Section", "Optimized Attainment Decryptor", "38.79", "5", "3", "2"),
    ("Wrecked Hull Section", "Optimized Augmentation Decryptor", "18.38", "10", "4", "4"),
    ("Wrecked Hull Section", "Parity Decryptor", "30.63", "6", "3", "2"),
    ("Wrecked Hull Section", "Process Decryptor", "22.46", "3", "5", "10"),
    ("Wrecked Hull Section", "Symmetry Decryptor", "20.42", "5", "3", "12"),
]


@pytest.mark.parametrize("name", ["Proteus", "Proteus Blueprint"])
def test_proteus_tech3(name):
    b = _invention(name, "--skill", "5")
    assert b["item"] == "Proteus (29988)"
    assert b["group"] == "Ship > Strategic Cruiser"
    assert b["market"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente")
    assert b["tech"] == "Tech III"
    assert b["base"] is None  # no Base line for Tech III
    assert b["datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Plasma Physics")
    assert b["per_run"] == "3"
    assert b["skills"] == (
        "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods")
    assert b["time"] == "60"
    assert b["header"] == T3_HEADER
    assert b["rows"] == PROTEUS_ROWS


def test_proteus_low_skill():
    b = _invention("Proteus", "--skill", "1")
    # 0.26 * (1 + 2/30 + 1/40) = 0.28383...
    assert b["rows"][0] == ("Intact Hull Section", "None", "28.38", "20", "2", "4")
    # 0.14 * 1.091666.. * 1.8 = 0.2751
    assert b["rows"][-7] == ("Wrecked Hull Section", "Attainment Decryptor",
                             "27.51", "7", "1", "8")
