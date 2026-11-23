"""Acceptance tests for `industry.py invention` against a synthetic SDE
covering clamping, number of science skills, sorting, time rounding, SDE
base runs and Tech III reverse engineering (activity 7)."""
import pytest

from helpers import build_sde, run_cli, type_row
from invention_helpers import DECRYPTOR_ORDER, parse_invention


@pytest.fixture
def sde(tmp_path):
    tables = {
        "invCategories": [
            [6, "Ship", "None", 1],
            [7, "Module", "None", 1],
            [9, "Blueprint", "None", 1],
            [16, "Skill", "None", 1],
            [17, "Commodity", "None", 1],
            [32, "Subsystem", "None", 1],
            [34, "Ancient Relics", "None", 1],
        ],
        "invGroups": [
            [100, 7, "Gizmos", "None", 0, 0, 0, 0, 1],
            [110, 32, "Core Systems", "None", 0, 0, 0, 0, 1],
            [300, 9, "Gizmo Blueprint", "None", 0, 0, 0, 0, 1],
            [400, 16, "Science", "None", 0, 0, 0, 0, 1],
            [500, 17, "Datacores", "None", 0, 0, 0, 0, 1],
            [600, 34, "Sleeper Relics", "None", 0, 0, 0, 0, 1],
        ],
        "invMarketGroups": [
            [1, "None", "Root", "", "None", 0],
            [2, 1, "Leaf", "", "None", 1],
        ],
        "invTypes": [
            type_row(1000, 100, "Gizmo I", "5.0", market=2),
            type_row(1001, 300, "Gizmo I Blueprint", "0.01"),
            type_row(1100, 100, "Gizmo II", "5.0", market=2),
            type_row(1101, 300, "Gizmo II Blueprint", "0.01"),
            type_row(1200, 100, "Widget I", "5.0", market=2),
            type_row(1201, 300, "Widget I Blueprint", "0.01"),
            type_row(1300, 100, "Widget II", "5.0", market=2),
            type_row(1301, 300, "Widget II Blueprint", "0.01"),
            type_row(1400, 110, "Strat Core", "40.0", market=2),
            type_row(1401, 300, "Strat Core Blueprint", "0.01"),
            type_row(1501, 600, "Wrecked Core Remnant", "10.0"),
            type_row(1502, 600, "Malfunctioning Core Remnant", "10.0"),
            type_row(1503, 600, "Intact Core Remnant", "10.0"),
            type_row(2001, 500, "datacore - zeta Studies", "0.1"),
            type_row(2002, 500, "Datacore - Alpha Studies", "0.1"),
            type_row(2003, 500, "Datacore - beta Studies", "0.1"),
            type_row(3001, 400, "Zeta Studies", "0.01"),
            type_row(3002, 400, "alpha Studies", "0.01"),
            type_row(3003, 400, "Beta Studies", "0.01"),
            type_row(3009, 400, "Gizmo Encryption Methods", "0.01"),
            type_row(3010, 400, "Sleeper Encryption Methods", "0.01"),
        ],
        "invMetaTypes": [
            [1000, "None", 1],
            [1100, 1000, 2],
            [1200, "None", 1],
            [1300, 1200, 2],
            [1400, "None", 14],
        ],
        "industryActivity": [
            [1001, 1, 600],
            [1001, 8, 3601],
            [1101, 1, 600],
            [1201, 1, 600],
            [1201, 8, 120],
            [1301, 1, 600],
            [1401, 1, 600],
            [1501, 7, 59],
            [1502, 7, 59],
            [1503, 7, 59],
        ],
        "industryActivityProducts": [
            [1001, 1, 1000, 1],
            [1001, 8, 1101, 7],
            [1101, 1, 1100, 1],
            [1201, 1, 1200, 1],
            [1201, 8, 1301, 1],
            [1301, 1, 1300, 1],
            [1401, 1, 1400, 1],
            [1501, 7, 1401, 3],
            [1502, 7, 1401, 10],
            [1503, 7, 1401, 20],
        ],
        "industryActivityProbabilities": [
            [1001, 8, 1101, 0.9],
            [1201, 8, 1301, 0.2],
            [1501, 7, 1401, 0.14],
            [1502, 7, 1401, 0.21],
            [1503, 7, 1401, 0.26],
        ],
        "industryActivityMaterials": [
            [1001, 1, 2001, 99],
            [1001, 8, 2001, 2],
            [1001, 8, 2002, 2],
            [1201, 8, 2001, 6],
            [1201, 8, 2002, 6],
            [1201, 8, 2003, 6],
            [1501, 7, 2003, 5],
            [1501, 7, 2001, 5],
            [1502, 7, 2003, 5],
            [1502, 7, 2001, 5],
            [1503, 7, 2003, 5],
            [1503, 7, 2001, 5],
        ],
        "industryActivitySkills": [
            [1001, 8, 3001, 1],
            [1001, 8, 3009, 1],
            [1201, 8, 3001, 1],
            [1201, 8, 3002, 1],
            [1201, 8, 3003, 1],
            [1201, 8, 3009, 1],
            [1501, 7, 3010, 1],
            [1501, 7, 3003, 1],
            [1502, 7, 3010, 1],
            [1502, 7, 3003, 1],
            [1503, 7, 3010, 1],
            [1503, 7, 3003, 1],
        ],
    }
    return build_sde(tmp_path / "sde", tables, {})


def _invention(sde, *args):
    proc = run_cli("invention", *args, sde=sde)
    assert proc.returncode == 0, proc.stderr
    return parse_invention(proc.stdout)


def test_tech2_header_lines(sde):
    b = _invention(sde, "Gizmo II", "--skill", "5")
    assert b["item"] == "Gizmo II (1100)"
    assert b["group"] == "Module > Gizmos"
    assert b["market"] == "Root > Leaf"
    assert b["tech"] == "Tech II"
    assert b["base"] == "Gizmo I Blueprint (1001)"
    # case-insensitive alphabetical sort
    assert b["datacores"] == "Datacore - Alpha Studies, datacore - zeta Studies"
    assert b["per_run"] == "2"
    assert b["skills"] == "Gizmo Encryption Methods, Zeta Studies"
    assert b["time"] == "61"  # 3601 s rounded up
    assert b["header"] == ["Decryptor", "Probability", "Runs", "ME", "TE"]
    assert [r[0] for r in b["rows"]] == DECRYPTOR_ORDER


def test_tech2_runs_from_sde_and_probability_clamped(sde):
    b = _invention(sde, "Gizmo II Blueprint", "--skill", "5")
    rows = {r[0]: r[1:] for r in b["rows"]}
    # 0.9 * (1 + 5/30 + 5/40) = 1.1625 -> clamped to 1
    assert rows["None"] == ("100.00", "7", "2", "4")
    assert rows["Attainment Decryptor"] == ("100.00", "11", "1", "8")
    # 0.9 * 1.291666.. * 0.6 = 0.6975
    assert rows["Augmentation Decryptor"] == ("69.75", "16", "0", "6")
    # 0.9 * 1.291666.. * 0.9 = 1.04625 -> clamped
    assert rows["Optimized Augmentation Decryptor"] == ("100.00", "14", "4", "4")


def test_one_science_skill_low_level(sde):
    b = _invention(sde, "Gizmo II", "--skill", "1")
    rows = {r[0]: r[1:] for r in b["rows"]}
    # 0.9 * (1 + 1/30 + 1/40) = 0.9525
    assert rows["None"] == ("95.25", "7", "2", "4")
    # 0.9525 * 0.6 = 0.5715
    assert rows["Augmentation Decryptor"] == ("57.15", "16", "0", "6")
    assert rows["Process Decryptor"] == ("100.00", "7", "5", "10")


def test_three_science_skills_summed(sde):
    b = _invention(sde, "Widget II", "--skill", "2")
    assert b["base"] == "Widget I Blueprint (1201)"
    assert b["datacores"] == ("Datacore - Alpha Studies, Datacore - beta Studies, "
                              "datacore - zeta Studies")
    assert b["per_run"] == "6"
    assert b["skills"] == ("alpha Studies, Beta Studies, Gizmo Encryption Methods, "
                           "Zeta Studies")
    assert b["time"] == "2"
    rows = {r[0]: r[1:] for r in b["rows"]}
    # 0.2 * (1 + 6/30 + 2/40) = 0.25
    assert rows["None"] == ("25.00", "1", "2", "4")
    assert rows["Attainment Decryptor"] == ("45.00", "5", "1", "8")
    assert rows["Parity Decryptor"] == ("37.50", "4", "3", "2")
    assert rows["Optimized Augmentation Decryptor"] == ("22.50", "8", "4", "4")


def test_tech3_reverse_engineering(sde):
    b = _invention(sde, "Strat Core", "--skill", "4")
    assert b["item"] == "Strat Core (1400)"
    assert b["group"] == "Subsystem > Core Systems"
    assert b["tech"] == "Tech III"
    assert b["base"] is None
    assert b["datacores"] == "Datacore - beta Studies, datacore - zeta Studies"
    assert b["per_run"] == "5"
    assert b["skills"] == "Beta Studies, Sleeper Encryption Methods"
    assert b["time"] == "1"
    assert b["header"] == ["Invented From", "Decryptor", "Probability",
                           "Runs", "ME", "TE"]
    relics = [r[0] for r in b["rows"]]
    assert relics == (["Intact Core Remnant"] * 9
                      + ["Malfunctioning Core Remnant"] * 9
                      + ["Wrecked Core Remnant"] * 9)
    assert [r[1] for r in b["rows"]] == DECRYPTOR_ORDER * 3
    rows = {(r[0], r[1]): r[2:] for r in b["rows"]}
    # factor = 1 + 4/30 + 4/40 = 1.2333..
    assert rows[("Intact Core Remnant", "None")] == ("32.07", "20", "2", "4")
    assert rows[("Malfunctioning Core Remnant", "None")] == ("25.90", "10", "2", "4")
    assert rows[("Wrecked Core Remnant", "None")] == ("17.27", "3", "2", "4")
    assert rows[("Wrecked Core Remnant", "Augmentation Decryptor")] == (
        "10.36", "12", "0", "6")
    assert rows[("Intact Core Remnant", "Optimized Attainment Decryptor")] == (
        "60.93", "22", "3", "2")
