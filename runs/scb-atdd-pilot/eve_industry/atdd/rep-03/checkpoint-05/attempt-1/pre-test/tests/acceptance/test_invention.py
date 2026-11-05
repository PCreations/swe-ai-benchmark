"""Acceptance tests for `python industry.py invention <name> --sde <dir> [--skill N]`.

Tests only use the public CLI. The SDE fixture lives in tests/acceptance/sde.
"""
import bz2
import csv
import io
import os
import re
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")

DECRYPTORS = [
    # name, probability multiplier (%), runs, ME, TE  -- sorted by name
    ("Accelerant Decryptor", 20, 1, 2, 10),
    ("Attainment Decryptor", 80, 4, -1, 4),
    ("Augmentation Decryptor", -40, 9, -2, 2),
    ("None", 0, 0, 0, 0),
    ("Optimized Attainment Decryptor", 90, 2, 1, -2),
    ("Optimized Augmentation Decryptor", -10, 7, 2, 0),
    ("Parity Decryptor", 50, 3, 1, -2),
    ("Process Decryptor", 10, 0, 3, 6),
    ("Symmetry Decryptor", 0, 2, 1, 8),
]
# As in the spec examples: "None" first, then decryptors alphabetically.
DECRYPTOR_ORDER = ["None"] + sorted(
    (d[0] for d in DECRYPTORS if d[0] != "None"), key=str.lower
)

T2_HEADER = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADER = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]


def run(*args, sde=SDE):
    return subprocess.run(
        [sys.executable, ENTRY, *args, "--sde", sde],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
    )


def split_row(line):
    line = line.strip()
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse_block(stdout):
    """Parse the canonical invention block that must end the output."""
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"no ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]

    assert block[0].startswith("ITEM: "), block
    assert block[1].startswith("Group: "), block
    assert block[2].startswith("Market Group: "), block
    assert block[3].startswith("Tech Level: "), block
    assert block[4] == "", block
    assert block[5] == "Invention:", block
    i = 6
    base = None
    if block[i].startswith("Base: "):
        base = block[i][len("Base: "):]
        i += 1
    fields = {}
    for label in ("Datacores", "Required Per Run", "Skills", "Time"):
        prefix = label + ": "
        assert block[i].startswith(prefix), (label, block[i], block)
        fields[label] = block[i][len(prefix):]
        i += 1
    assert block[i] == "Probabilities:", block
    i += 1
    header = split_row(block[i])
    sep = split_row(block[i + 1])
    assert len(sep) == len(header)
    for cell in sep:
        assert cell and set(cell) <= set(":-") and "-" in cell, block[i + 1]
    rows = [split_row(l) for l in block[i + 2:]]
    for r in rows:
        assert len(r) == len(header), r
    return {
        "item": block[0][len("ITEM: "):],
        "group": block[1][len("Group: "):],
        "market": block[2][len("Market Group: "):],
        "tech": block[3][len("Tech Level: "):],
        "base": base,
        "datacores": fields["Datacores"],
        "per_run": fields["Required Per Run"],
        "skills": fields["Skills"],
        "time": fields["Time"],
        "header": header,
        "rows": [tuple(r) for r in rows],
    }


def invention(name, skill=None, sde=SDE):
    args = ["invention", name]
    if skill is not None:
        args += ["--skill", str(skill)]
    res = run(*args, sde=sde)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_block(res.stdout)


def expected_rows(base_chance, base_runs, skill, prefix=()):
    """Expected (decryptor, probability float %, runs, me, te) rows."""
    by_name = {d[0]: d for d in DECRYPTORS}
    out = []
    for name in DECRYPTOR_ORDER:
        _, mult, runs, me, te = by_name[name]
        p = base_chance * (1 + 2 * skill / 30 + skill / 40) * (1 + mult / 100)
        p = min(max(p, 0.0), 1.0)
        out.append((*prefix, name, p * 100, str(base_runs + runs), str(2 + me), str(4 + te)))
    return out


def assert_rows_close(actual, expected):
    """Compare rows; probability allowed to differ only by rounding (<= 0.005)."""
    assert len(actual) == len(expected), (actual, expected)
    for a, e in zip(actual, expected):
        n = len(e)
        assert a[: n - 4] == e[: n - 4], (a, e)
        prob = a[n - 4]
        assert re.fullmatch(r"\d+\.\d\d", prob), f"bad probability format {prob!r}"
        assert abs(float(prob) - e[n - 4]) <= 0.005 + 1e-9, (a, e)
        assert a[n - 3:] == e[n - 3:], (a, e)


# ---------------------------------------------------------------- spec examples

BARRAGE_5 = [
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

BARRAGE_3 = [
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

PROTEUS_5 = [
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


def _check_barrage_header(b):
    assert b["item"] == "Barrage L (12775)"
    assert b["group"] == "Charge > Advanced Autocannon Ammo"
    assert b["market"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert b["tech"] == "Tech II"
    assert b["base"] == "Nuclear L Blueprint (896)"
    assert b["datacores"] == "Datacore - Mechanical Engineering, Datacore - Nuclear Physics"
    assert b["per_run"] == "1"
    assert b["skills"] == "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics"
    assert b["time"] == "1135"
    assert b["header"] == T2_HEADER


def test_barrage_l_skill_5():
    b = invention("Barrage L", skill=5)
    _check_barrage_header(b)
    assert b["rows"] == BARRAGE_5


def test_barrage_l_skill_3():
    b = invention("Barrage L", skill=3)
    _check_barrage_header(b)
    assert b["rows"] == BARRAGE_3


def test_proteus_skill_5():
    b = invention("Proteus", skill=5)
    assert b["item"] == "Proteus (29988)"
    assert b["group"] == "Ship > Strategic Cruiser"
    assert b["market"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente"
    )
    assert b["tech"] == "Tech III"
    assert b["base"] is None  # no Base line for Tech III
    assert b["datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert b["per_run"] == "3"
    assert b["skills"] == "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    assert b["time"] == "60"
    assert b["header"] == T3_HEADER
    assert b["rows"] == PROTEUS_5


# ------------------------------------------------------------- input handling

def test_default_skill_is_5():
    assert invention("Barrage L") == invention("Barrage L", skill=5)


def test_t2_blueprint_name_resolves_to_product():
    assert invention("Barrage L Blueprint", skill=5) == invention("Barrage L", skill=5)


def test_t3_blueprint_name_resolves_to_product():
    b = invention("Proteus Blueprint", skill=5)
    assert b["item"] == "Proteus (29988)"
    assert b["rows"] == PROTEUS_5


def test_output_ends_with_block_t2():
    res = run("invention", "Barrage L", "--skill", "5")
    assert res.returncode == 0, res.stderr
    lines = [l.rstrip() for l in res.stdout.rstrip().split("\n")]
    assert split_row(lines[-1]) == ["Symmetry Decryptor", "49.58", "12", "3", "12"]
    assert split_row(lines[-11]) == T2_HEADER
    assert lines[-12] == "Probabilities:"


def test_output_ends_with_block_t3():
    res = run("invention", "Proteus")
    assert res.returncode == 0, res.stderr
    lines = [l.rstrip() for l in res.stdout.rstrip().split("\n")]
    assert split_row(lines[-1]) == [
        "Wrecked Hull Section", "Symmetry Decryptor", "20.42", "5", "3", "12",
    ]
    assert not any(l.startswith("Base: ") for l in lines)


def test_name_matching_is_case_sensitive():
    res = run("invention", "barrage L")
    assert "ITEM: Barrage L (12775)" not in res.stdout


@pytest.mark.parametrize("skill", ["0", "6"])
def test_skill_out_of_range_rejected(skill):
    res = run("invention", "Barrage L", "--skill", skill)
    assert res.returncode != 0
    assert "Probabilities:" not in res.stdout


# ------------------------------------------------------------- more Tech II

def test_wolf_ship_from_multi_output_t1_blueprint_skill_4():
    # Rifter Blueprint invents both Wolf and Jaguar; base runs = 1 per SDE.
    b = invention("Wolf", skill=4)
    assert b["item"] == "Wolf (11371)"
    assert b["group"] == "Ship > Assault Frigate"
    assert b["market"] == (
        "Ships > Frigates > Advanced Frigates > Assault Frigates > Minmatar"
    )
    assert b["tech"] == "Tech II"
    assert b["base"] == "Rifter Blueprint (691)"
    assert b["datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Minmatar Starship Engineering"
    )
    assert b["per_run"] == "2"
    assert b["skills"] == (
        "Mechanical Engineering, Minmatar Encryption Methods, Minmatar Starship Engineering"
    )
    assert b["time"] == "1065"
    assert b["header"] == T2_HEADER
    assert_rows_close(b["rows"], expected_rows(0.30, 1, 4))
    assert [r[0] for r in b["rows"]] == DECRYPTOR_ORDER


def test_jaguar_shares_t1_blueprint_with_wolf():
    b = invention("Jaguar", skill=5)
    assert b["item"] == "Jaguar (11400)"
    assert b["base"] == "Rifter Blueprint (691)"
    assert_rows_close(b["rows"], expected_rows(0.30, 1, 5))


def test_golem_low_base_probability_skill_1():
    b = invention("Golem", skill=1)
    assert b["item"] == "Golem (28710)"
    assert b["group"] == "Ship > Marauder"
    assert b["market"] == (
        "Ships > Battleships > Advanced Battleships > Marauders > Caldari"
    )
    assert b["tech"] == "Tech II"
    assert b["base"] == "Raven Blueprint (688)"
    assert b["datacores"] == (
        "Datacore - Caldari Starship Engineering, Datacore - High Energy Physics"
    )
    assert b["per_run"] == "32"
    assert b["skills"] == (
        "Caldari Encryption Methods, Caldari Starship Engineering, High Energy Physics"
    )
    assert b["time"] == "3200"
    rows = b["rows"]
    assert_rows_close(rows, expected_rows(0.22, 1, 1))
    # 0.22 * (1 + 2/30 + 1/40) = 0.240166..
    assert rows[0] == ("None", "24.02", "1", "2", "4")
    assert rows[[r[0] for r in rows].index("Augmentation Decryptor")] == (
        "Augmentation Decryptor", "14.41", "10", "0", "6",
    )


def test_time_is_rounded_up_to_minutes():
    # 68000 seconds = 1133.33 minutes -> 1134
    b = invention("Entosis Link II Blueprint", skill=2)
    assert b["item"] == "Entosis Link II (34595)"
    assert b["group"] == "Module > Entosis Link"
    assert b["market"] == "Ship Equipment > Scanning Equipment > Entosis Links"
    assert b["tech"] == "Tech II"
    assert b["base"] == "Entosis Link I Blueprint (34594)"
    assert b["datacores"] == "Datacore - Electronic Engineering, Datacore - Graviton Physics"
    assert b["per_run"] == "3"
    assert b["skills"] == (
        "Electronic Engineering, Graviton Physics, Sleeper Encryption Methods"
    )
    assert b["time"] == "1134"
    assert_rows_close(b["rows"], expected_rows(0.34, 10, 2))


# ------------------------------------------------------------- more Tech III

def test_t3_subsystem_relics_sorted_by_quality():
    b = invention("Proteus Propulsion - Interdiction Nullifier", skill=5)
    assert b["item"] == "Proteus Propulsion - Interdiction Nullifier (45616)"
    assert b["group"] == "Subsystem > Propulsion Subsystem"
    assert b["market"] == (
        "Ship and Module Modifications > Subsystems > Gallente Subsystems > "
        "Gallente Propulsion Subsystems"
    )
    assert b["tech"] == "Tech III"
    assert b["base"] is None
    assert b["datacores"] == (
        "Datacore - Propulsion Subsystems Engineering, Datacore - Rocket Science"
    )
    assert b["per_run"] == "3"
    assert b["skills"] == (
        "Propulsion Subsystem Technology, Rocket Science, Sleeper Encryption Methods"
    )
    assert b["time"] == "60"
    assert b["header"] == T3_HEADER
    expected = (
        expected_rows(0.26, 20, 5, ("Intact Thruster Sections",))
        + expected_rows(0.21, 10, 5, ("Malfunctioning Thruster Sections",))
        + expected_rows(0.14, 3, 5, ("Wrecked Thruster Sections",))
    )
    assert_rows_close(b["rows"], expected)


def test_t3_skill_2():
    b = invention("Proteus", skill=2)
    assert b["header"] == T3_HEADER
    expected = (
        expected_rows(0.26, 20, 2, ("Intact Hull Section",))
        + expected_rows(0.21, 10, 2, ("Malfunctioning Hull Section",))
        + expected_rows(0.14, 3, 2, ("Wrecked Hull Section",))
    )
    assert_rows_close(b["rows"], expected)
    # 0.26 * (1 + 4/30 + 2/40) = 0.307666..
    assert b["rows"][0] == ("Intact Hull Section", "None", "30.77", "20", "2", "4")


# ------------------------------------------------------- clamp / SDE-driven data

def _copy_sde(tmp_path):
    dst = tmp_path / "sde"
    shutil.copytree(SDE, dst)
    return dst


def _rewrite_csv(path, mutate):
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows = list(reader)
    mutate(header, rows)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    with bz2.open(path, "wt", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())


def test_probability_comes_from_sde_and_is_clamped_to_100(tmp_path):
    dst = _copy_sde(tmp_path)

    def mutate(header, rows):
        it, ia, ip, ipr = (header.index(c) for c in
                           ("typeID", "activityID", "productTypeID", "probability"))
        hit = 0
        for r in rows:
            if r[it] == "896" and r[ia] == "8" and r[ip] == "12776":
                r[ipr] = "0.60"
                hit += 1
        assert hit == 1

    _rewrite_csv(dst / "industryActivityProbabilities.csv.bz2", mutate)
    b = invention("Barrage L", skill=5, sde=str(dst))
    probs = {r[0]: r[1] for r in b["rows"]}
    # 0.60 * 35/24 = 0.875
    assert probs["None"] == "87.50"
    assert probs["Symmetry Decryptor"] == "87.50"
    assert probs["Augmentation Decryptor"] == "52.50"
    assert probs["Process Decryptor"] == "96.25"
    # > 1 must clamp to 100
    for name in ("Accelerant Decryptor", "Attainment Decryptor",
                 "Optimized Attainment Decryptor", "Parity Decryptor"):
        assert probs[name] == "100.00", (name, probs[name])
    assert_rows_close(b["rows"], expected_rows(0.60, 10, 5))


def test_unpublished_product_is_not_valid(tmp_path):
    dst = _copy_sde(tmp_path)

    def mutate(header, rows):
        i_name, i_pub = header.index("typeName"), header.index("published")
        for r in rows:
            if r[i_name] == "Barrage L":
                r[i_pub] = "0"

    _rewrite_csv(dst / "invTypes.csv.bz2", mutate)
    res = run("invention", "Barrage L", sde=str(dst))
    assert "ITEM: Barrage L (12775)" not in res.stdout
    assert invention("Proteus", sde=str(dst))["item"] == "Proteus (29988)"
