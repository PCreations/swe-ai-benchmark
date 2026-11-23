"""Acceptance tests for `python industry.py invention <name> --sde <dir> [--skill N]`."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SDE = Path(__file__).resolve().parent / "sde"
TIMEOUT = 50

DECRYPTORS = [
    # name, probability multiplier (%), runs, ME, TE
    ("None", 0, 0, 0, 0),
    ("Accelerant Decryptor", 20, 1, 2, 10),
    ("Attainment Decryptor", 80, 4, -1, 4),
    ("Augmentation Decryptor", -40, 9, -2, 2),
    ("Optimized Attainment Decryptor", 90, 2, 1, -2),
    ("Optimized Augmentation Decryptor", -10, 7, 2, 0),
    ("Parity Decryptor", 50, 3, 1, -2),
    ("Process Decryptor", 10, 0, 3, 6),
    ("Symmetry Decryptor", 0, 2, 1, 8),
]
DECRYPTOR_NAMES = [d[0] for d in DECRYPTORS]


def run(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def invention_raw(name, *extra):
    proc = run("invention", name, "--sde", str(SDE), *extra)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return proc.stdout


def invention(name, *extra):
    return parse_block(invention_raw(name, *extra))


def cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), f"not a table line: {line!r}"
    return [c.strip() for c in s[1:-1].split("|")]


def parse_block(out):
    lines = [l.rstrip() for l in out.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{out}"
    block = lines[starts[-1]:]
    assert block[0].startswith("ITEM: ")
    assert block[1].startswith("Group: ")
    assert block[2].startswith("Market Group: ")
    assert block[3].startswith("Tech Level: ")
    assert block[4].strip() == ""
    assert block[5] == "Invention:"
    i = 6
    result = {
        "item": block[0][len("ITEM: "):].strip(),
        "group": block[1][len("Group: "):].strip(),
        "market": block[2][len("Market Group: "):].strip(),
        "tech": block[3][len("Tech Level: "):].strip(),
        "base": None,
    }
    if block[i].startswith("Base: "):
        result["base"] = block[i][len("Base: "):].strip()
        i += 1
    for key, label in (("datacores", "Datacores: "), ("per_run", "Required Per Run: "),
                       ("skills", "Skills: "), ("time", "Time: ")):
        assert block[i].startswith(label), f"expected {label!r}, got {block[i]!r}"
        result[key] = block[i][len(label):].strip()
        i += 1
    assert block[i] == "Probabilities:", block[i]
    i += 1
    result["columns"] = cells(block[i])
    sep = block[i + 1].strip()
    assert sep.startswith("|") and set(sep) <= set("|:- "), sep
    rows = []
    for l in block[i + 2:]:
        c = cells(l)
        assert len(c) == len(result["columns"]), l
        rows.append(tuple(c))
    result["rows"] = rows
    return result


T2_COLUMNS = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_COLUMNS = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]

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


def check_barrage_header(b):
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    assert b["tech"] == "Tech II"
    assert b["base"] == "Nuclear L Blueprint (896)"
    assert b["datacores"] == "Datacore - Mechanical Engineering, Datacore - Nuclear Physics"
    assert b["per_run"] == "1"
    assert b["skills"] == "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics"
    assert b["time"] == "1135"
    assert b["columns"] == T2_COLUMNS


def test_barrage_l_skill_5():
    b = invention("Barrage L", "--skill", "5")
    check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL5


def test_barrage_l_skill_3():
    b = invention("Barrage L", "--skill", "3")
    check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL3


def test_default_skill_is_5():
    b = invention("Barrage L")
    check_barrage_header(b)
    assert b["rows"] == BARRAGE_SKILL5


def test_blueprint_name_resolves_to_product():
    assert invention("Barrage L Blueprint", "--skill", "3") == invention("Barrage L", "--skill", "3")


def expected_prob(base, skill, mult):
    return base * (1 + (2 * skill) / 30 + skill / 40) * (1 + mult / 100) * 100


@pytest.mark.parametrize("skill", [1, 2, 4])
def test_skill_levels_scale_probability(skill):
    b = invention("Barrage L", "--skill", str(skill))
    check_barrage_header(b)
    assert [r[0] for r in b["rows"]] == DECRYPTOR_NAMES
    for row, (name, mult, runs, me, te) in zip(b["rows"], DECRYPTORS):
        assert float(row[1]) == pytest.approx(expected_prob(0.34, skill, mult), abs=0.0051), row
        assert len(row[1].split(".")[1]) == 2, row
        assert row[2:] == (str(10 + runs), str(2 + me), str(4 + te))


def test_tech_ii_ship_cerberus():
    b = invention("Cerberus")
    assert b["item"] == "Cerberus (11993)"
    assert b["group"] == "Ship > Heavy Assault Cruiser"
    assert b["market"] == "Ships > Cruisers > Advanced Cruisers > Heavy Assault Cruisers > Caldari"
    assert b["tech"] == "Tech II"
    assert b["base"] == "Caracal Blueprint (687)"
    assert b["datacores"] == "Datacore - Caldari Starship Engineering, Datacore - High Energy Physics"
    assert b["per_run"] == "8"
    assert b["skills"] == "Caldari Encryption Methods, Caldari Starship Engineering, High Energy Physics"
    assert b["time"] == "2135"
    assert b["columns"] == T2_COLUMNS
    assert [r[0] for r in b["rows"]] == DECRYPTOR_NAMES
    for row, (name, mult, runs, me, te) in zip(b["rows"], DECRYPTORS):
        assert float(row[1]) == pytest.approx(expected_prob(0.26, 5, mult), abs=0.0051), row
        assert len(row[1].split(".")[1]) == 2, row
        assert row[2:] == (str(1 + runs), str(2 + me), str(4 + te))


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


def test_proteus_tech_iii():
    b = invention("Proteus", "--skill", "5")
    assert b["item"] == "Proteus (29988)"
    assert b["group"] == "Ship > Strategic Cruiser"
    assert b["market"] == "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente"
    assert b["tech"] == "Tech III"
    assert b["base"] is None, "Tech III must not print a Base line"
    assert b["datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert b["per_run"] == "3"
    assert b["skills"] == "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    assert b["time"] == "60"
    assert b["columns"] == T3_COLUMNS
    assert b["rows"] == PROTEUS_ROWS


def test_proteus_blueprint_name_resolves():
    assert invention("Proteus Blueprint") == invention("Proteus", "--skill", "5")


RELICS = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]


def test_svipul_tech_iii_skill_2():
    b = invention("Svipul", "--skill", "2")
    assert b["item"] == "Svipul (34562)"
    assert b["group"] == "Ship > Tactical Destroyer"
    assert b["market"] == "Ships > Destroyers > Advanced Destroyers > Tactical Destroyers > Minmatar"
    assert b["tech"] == "Tech III"
    assert b["base"] is None
    assert b["datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert b["per_run"] == "3"
    assert b["skills"] == "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    assert b["time"] == "60"
    assert b["columns"] == T3_COLUMNS
    assert len(b["rows"]) == 27
    expected_from = [f"Small {q} Hull Section" for q, _, _ in RELICS for _ in DECRYPTORS]
    assert [r[0] for r in b["rows"]] == expected_from
    assert [r[1] for r in b["rows"]] == DECRYPTOR_NAMES * 3
    i = 0
    for _, base, base_runs in RELICS:
        for name, mult, runs, me, te in DECRYPTORS:
            row = b["rows"][i]
            i += 1
            assert float(row[2]) == pytest.approx(expected_prob(base, 2, mult), abs=0.0051), row
            assert len(row[2].split(".")[1]) == 2, row
            assert row[3:] == (str(base_runs + runs), str(2 + me), str(4 + te))


def test_block_is_last_in_output():
    out = invention_raw("Barrage L")
    lines = [l for l in out.splitlines() if l.strip()]
    assert cells(lines[-1]) == list(BARRAGE_SKILL5[-1])
    out = invention_raw("Proteus")
    lines = [l for l in out.splitlines() if l.strip()]
    assert cells(lines[-1]) == list(PROTEUS_ROWS[-1])


def test_tech_ii_has_no_invented_from_column():
    out = invention_raw("Barrage L")
    assert "Invented From" not in out.split("Probabilities:")[-1]
