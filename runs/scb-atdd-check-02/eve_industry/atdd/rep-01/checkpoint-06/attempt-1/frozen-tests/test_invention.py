"""Acceptance tests for `industry.py invention` (checkpoint 2)."""
import re

import pytest

from conftest import SDE_DIR, SEP_RE, _cells, run_cli


def run_invention(name, *extra):
    return run_cli("invention", name, "--sde", str(SDE_DIR), *extra)


def parse_invention(stdout):
    """Parse the canonical invention block that must terminate stdout."""
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    idx = None
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("ITEM: "):
            idx = i
            break
    assert idx is not None, f"no ITEM line in output:\n{stdout}"
    block = lines[idx:]

    def field(line, label):
        prefix = label + ": "
        assert line.startswith(prefix), f"expected {label!r} line, got {line!r}"
        return line[len(prefix):]

    m = re.fullmatch(r"ITEM: (.+) \((\d+)\)", block[0])
    assert m, block[0]
    res = {"name": m.group(1), "type_id": int(m.group(2))}
    res["group"] = field(block[1], "Group")
    res["market_group"] = field(block[2], "Market Group")
    res["tech_level"] = field(block[3], "Tech Level")
    assert block[4].strip() == "", f"expected blank line, got {block[4]!r}"
    assert block[5] == "Invention:", block[5]
    i = 6
    if block[i].startswith("Base: "):
        res["base"] = field(block[i], "Base")
        i += 1
    else:
        res["base"] = None
    res["datacores"] = field(block[i], "Datacores"); i += 1
    res["required_per_run"] = field(block[i], "Required Per Run"); i += 1
    res["skills"] = field(block[i], "Skills"); i += 1
    res["time"] = field(block[i], "Time"); i += 1
    assert block[i] == "Probabilities:", block[i]; i += 1
    res["header"] = _cells(block[i]); i += 1
    assert SEP_RE.match(block[i].strip()), f"bad separator row: {block[i]!r}"
    i += 1
    rows = []
    for line in block[i:]:
        cells = _cells(line)
        assert len(cells) == len(res["header"]), line
        rows.append(tuple(cells))
    res["rows"] = rows
    return res


@pytest.fixture
def invention():
    def _go(name, *extra):
        proc = run_invention(name, *extra)
        assert proc.returncode == 0, (
            f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        return parse_invention(proc.stdout)

    return _go


T2_HEADER = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADER = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]

# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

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


def _check_barrage_header(r):
    assert r["name"] == "Barrage L"
    assert r["type_id"] == 12775
    assert r["group"] == "Charge > Advanced Autocannon Ammo"
    assert r["market_group"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert r["tech_level"] == "Tech II"
    assert r["base"] == "Nuclear L Blueprint (896)"
    assert r["datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Nuclear Physics"
    )
    assert r["required_per_run"] == "1"
    assert r["skills"] == (
        "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics"
    )
    assert r["time"] == "1135"
    assert r["header"] == T2_HEADER


def test_barrage_l_skill_5(invention):
    r = invention("Barrage L", "--skill", "5")
    _check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL5


def test_barrage_l_skill_3(invention):
    r = invention("Barrage L", "--skill", "3")
    _check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL3


def test_barrage_l_default_skill_is_5(invention):
    r = invention("Barrage L")
    _check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL5


def test_barrage_l_blueprint_name_resolves_to_product(invention):
    assert invention("Barrage L Blueprint", "--skill", "3") == invention(
        "Barrage L", "--skill", "3"
    )


PROTEUS_DECRYPTOR_DELTAS = [
    # name, runs, me, te
    ("None", 0, 2, 4),
    ("Accelerant Decryptor", 1, 4, 14),
    ("Attainment Decryptor", 4, 1, 8),
    ("Augmentation Decryptor", 9, 0, 6),
    ("Optimized Attainment Decryptor", 2, 3, 2),
    ("Optimized Augmentation Decryptor", 7, 4, 4),
    ("Parity Decryptor", 3, 3, 2),
    ("Process Decryptor", 0, 5, 10),
    ("Symmetry Decryptor", 2, 3, 12),
]

PROTEUS_PROBS = {
    "Intact Hull Section": (20, ["37.92", "45.50", "68.25", "22.75", "72.04",
                                 "34.13", "56.88", "41.71", "37.92"]),
    "Malfunctioning Hull Section": (10, ["30.63", "36.75", "55.12", "18.38", "58.19",
                                         "27.56", "45.94", "33.69", "30.63"]),
    "Wrecked Hull Section": (3, ["20.42", "24.50", "36.75", "12.25", "38.79",
                                 "18.38", "30.63", "22.46", "20.42"]),
}


def _proteus_rows():
    rows = []
    for relic in ("Intact Hull Section", "Malfunctioning Hull Section",
                  "Wrecked Hull Section"):
        base_runs, probs = PROTEUS_PROBS[relic]
        for (dec, runs, me, te), p in zip(PROTEUS_DECRYPTOR_DELTAS, probs):
            rows.append((relic, dec, p, str(base_runs + runs), str(me), str(te)))
    return rows


def _check_proteus_header(r):
    assert r["name"] == "Proteus"
    assert r["type_id"] == 29988
    assert r["group"] == "Ship > Strategic Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente"
    )
    assert r["tech_level"] == "Tech III"
    assert r["base"] is None, "Tech III must not print a Base line"
    assert r["datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert r["required_per_run"] == "3"
    assert r["skills"] == (
        "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    )
    assert r["time"] == "60"
    assert r["header"] == T3_HEADER


def test_proteus_skill_5(invention):
    r = invention("Proteus", "--skill", "5")
    _check_proteus_header(r)
    assert r["rows"] == _proteus_rows()


def test_proteus_blueprint_name_resolves_to_product(invention):
    assert invention("Proteus Blueprint") == invention("Proteus", "--skill", "5")


def test_output_ends_with_last_table_row():
    proc = run_invention("Barrage L", "--skill", "5")
    assert proc.returncode == 0, proc.stderr
    last = proc.stdout.rstrip("\n").split("\n")[-1]
    assert last.strip().startswith("| Symmetry Decryptor"), last


# ---------------------------------------------------------------------------
# Additional cases derived from the SDE + spec formula
# ---------------------------------------------------------------------------

ISHTAR_SKILL4 = [
    ("None", "35.53", "1", "2", "4"),
    ("Accelerant Decryptor", "42.64", "2", "4", "14"),
    ("Attainment Decryptor", "63.96", "5", "1", "8"),
    ("Augmentation Decryptor", "21.32", "10", "0", "6"),
    ("Optimized Attainment Decryptor", "67.51", "3", "3", "2"),
    ("Optimized Augmentation Decryptor", "31.98", "8", "4", "4"),
    ("Parity Decryptor", "53.30", "4", "3", "2"),
    ("Process Decryptor", "39.09", "1", "5", "10"),
    ("Symmetry Decryptor", "35.53", "3", "3", "12"),
]


def test_tech2_ship_ishtar_skill_4(invention):
    r = invention("Ishtar", "--skill", "4")
    assert r["name"] == "Ishtar"
    assert r["type_id"] == 12005
    assert r["group"] == "Ship > Heavy Assault Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Heavy Assault Cruisers > Gallente"
    )
    assert r["tech_level"] == "Tech II"
    assert r["base"] == "Vexor Blueprint (971)"
    assert r["datacores"] == (
        "Datacore - Gallentean Starship Engineering, Datacore - Mechanical Engineering"
    )
    assert r["required_per_run"] == "8"
    assert r["skills"] == (
        "Gallente Encryption Methods, Gallente Starship Engineering, "
        "Mechanical Engineering"
    )
    assert r["time"] == "2135"
    assert r["header"] == T2_HEADER
    assert r["rows"] == ISHTAR_SKILL4


DC2_SKILL2 = [
    ("None", "40.23", "10", "2", "4"),
    ("Accelerant Decryptor", "48.28", "11", "4", "14"),
    ("Attainment Decryptor", "72.42", "14", "1", "8"),
    ("Augmentation Decryptor", "24.14", "19", "0", "6"),
    ("Optimized Attainment Decryptor", "76.44", "12", "3", "2"),
    ("Optimized Augmentation Decryptor", "36.21", "17", "4", "4"),
    ("Parity Decryptor", "60.35", "13", "3", "2"),
    ("Process Decryptor", "44.26", "10", "5", "10"),
    ("Symmetry Decryptor", "40.23", "12", "3", "12"),
]


def test_tech2_module_damage_control_ii_blueprint_skill_2(invention):
    r = invention("Damage Control II Blueprint", "--skill", "2")
    assert r["name"] == "Damage Control II"
    assert r["type_id"] == 2048
    assert r["group"] == "Module > Damage Control"
    assert r["market_group"] == "Ship Equipment > Hull & Armor > Damage Controls"
    assert r["tech_level"] == "Tech II"
    assert r["base"] == "Damage Control I Blueprint (2047)"
    assert r["datacores"] == (
        "Datacore - Molecular Engineering, Datacore - Nanite Engineering"
    )
    assert r["required_per_run"] == "2"
    assert r["skills"] == (
        "Gallente Encryption Methods, Molecular Engineering, Nanite Engineering"
    )
    assert r["time"] == "230"
    assert r["header"] == T2_HEADER
    assert r["rows"] == DC2_SKILL2


CONFESSOR_PROBS = {
    "Small Intact Hull Section": (20, ["35.53", "42.64", "63.96", "21.32", "67.51",
                                       "31.98", "53.30", "39.09", "35.53"]),
    "Small Malfunctioning Hull Section": (10, ["28.70", "34.44", "51.66", "17.22",
                                               "54.53", "25.83", "43.05", "31.57",
                                               "28.70"]),
    "Small Wrecked Hull Section": (3, ["19.13", "22.96", "34.44", "11.48", "36.35",
                                       "17.22", "28.70", "21.05", "19.13"]),
}


def test_tech3_tactical_destroyer_confessor_skill_4(invention):
    r = invention("Confessor", "--skill", "4")
    assert r["name"] == "Confessor"
    assert r["type_id"] == 34317
    assert r["group"] == "Ship > Tactical Destroyer"
    assert r["market_group"] == (
        "Ships > Destroyers > Advanced Destroyers > Tactical Destroyers > Amarr"
    )
    assert r["tech_level"] == "Tech III"
    assert r["base"] is None
    assert r["datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert r["required_per_run"] == "3"
    assert r["skills"] == (
        "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    )
    assert r["time"] == "60"
    assert r["header"] == T3_HEADER
    expected = []
    for relic in ("Small Intact Hull Section", "Small Malfunctioning Hull Section",
                  "Small Wrecked Hull Section"):
        base_runs, probs = CONFESSOR_PROBS[relic]
        for (dec, runs, me, te), p in zip(PROTEUS_DECRYPTOR_DELTAS, probs):
            expected.append((relic, dec, p, str(base_runs + runs), str(me), str(te)))
    assert r["rows"] == expected


@pytest.mark.parametrize("skill", ["1", "2", "3", "4", "5"])
def test_probability_increases_with_skill_and_layout_is_stable(invention, skill):
    r = invention("Barrage L", "--skill", skill)
    assert [row[0] for row in r["rows"]] == [row[0] for row in BARRAGE_SKILL5]
    # Runs/ME/TE do not depend on skill level.
    assert [row[2:] for row in r["rows"]] == [row[2:] for row in BARRAGE_SKILL5]
    s = int(skill)
    expected_none = 0.34 * (1 + 2 * s / 30 + s / 40) * 100
    assert float(r["rows"][0][1]) == pytest.approx(expected_none, abs=0.006)
    assert re.fullmatch(r"\d+\.\d\d", r["rows"][0][1])


def test_invention_output_is_deterministic():
    a = run_invention("Proteus", "--skill", "4")
    b = run_invention("Proteus", "--skill", "4")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_recipe_command_still_works_alongside_invention():
    proc = run_cli("recipe", "Barrage L", "--sde", str(SDE_DIR))
    assert proc.returncode == 0, proc.stderr
    assert "Recipe:" in proc.stdout


@pytest.mark.parametrize("skill", ["0", "6"])
def test_skill_out_of_range_is_rejected(skill):
    proc = run_invention("Barrage L", "--skill", skill)
    assert proc.returncode != 0
