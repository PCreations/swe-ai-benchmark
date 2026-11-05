import os

import pytest

import industry

SDE_DIR = os.path.join(os.path.dirname(__file__), "acceptance", "sde")
CONFIG = {"te_bonus": 20, "invention_skill": 3, "split_days": 30,
          "component_me": 10, "component_te": 20}


@pytest.fixture(scope="module")
def sde():
    return industry.SDE(SDE_DIR)


def write(tmp_path, text):
    p = tmp_path / "f.txt"
    p.write_text(text)
    return str(p)


def test_parse_lenient_and_summed(sde, tmp_path):
    path = write(tmp_path, "Hydrogen Fuel Block 1000 hangar 2\n\n"
                           "R.A.M.- Ammunition Tech\t5 x\nHydrogen Fuel Block 1,000\n")
    got = industry.parse_stock_file(sde, path)
    assert got == {sde.names["Hydrogen Fuel Block"]: 2000,
                   sde.names["R.A.M.- Ammunition Tech"]: 5}


def test_parse_rejects_unknown_item(sde, tmp_path):
    with pytest.raises(industry.SDEError):
        industry.parse_stock_file(sde, write(tmp_path, "Not An Item 5\n"))


def test_satisfied_target_not_listed(sde):
    rifter = sde.names["Rifter"]
    mats, jobs = industry.build_plan(sde, "Barrage L 10 None x10", CONFIG, True,
                                     {rifter: 100}, {rifter: 10})
    assert "Rifter" not in [m[0] for m in mats]
    assert "Rifter Blueprint" not in [j[0] for j in jobs]


def test_buildable_target_built_without_build_all(sde):
    rifter = sde.names["Rifter"]
    mats, jobs = industry.build_plan(sde, "Barrage L 10 None x10", CONFIG, False,
                                     {rifter: 4}, {rifter: 10})
    assert ("Rifter Blueprint", "6") in [(j[0], j[1]) for j in jobs]
    row = [m for m in mats if m[0] == "Rifter"][0]
    assert row[3:] == ("4", "10")
