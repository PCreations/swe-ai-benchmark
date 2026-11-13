"""Acceptance tests for `python industry.py invention <name> --sde <dir> [--skill N]`.

The fixture SDE in ``sde_invention/`` is a subset of the real Static Data
Export (Barrage L and its Tech I blueprint, Proteus and its three hull-section
relics, decryptors, datacores and skills) plus a synthetic Tech II item
(type IDs 990100+) exercising probability clamping, time rounding,
case-insensitive sorting and a datacore quantity greater than one.
"""
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
PROGRAM = os.path.join(ROOT, "industry.py")
FIXTURE_SDE = os.path.join(HERE, "sde_invention")
REAL_SDE = os.path.join(ROOT, "sde")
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
RELICS = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]


def run(*args, sde=FIXTURE_SDE):
    cmd = [sys.executable, PROGRAM, *args, "--sde", sde]
    return subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def cells(line):
    assert line.startswith("|") and line.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in line[1:-1].split("|")]


def parse(stdout):
    lines = [ln.rstrip() for ln in stdout.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("ITEM: ")]
    assert starts, "no 'ITEM:' line in output:\n" + stdout
    block = lines[starts[-1]:]
    text = "\n".join(block)
    rep = {}
    i = 0

    def take(label):
        nonlocal i
        assert i < len(block), f"missing {label!r} line:\n{text}"
        prefix = label + ": "
        assert block[i].startswith(prefix), f"expected {prefix!r}, got {block[i]!r}\n{text}"
        rep[label] = block[i][len(prefix):].strip()
        i += 1

    for label in ("ITEM", "Group", "Market Group", "Tech Level"):
        take(label)
    assert block[i] == "", f"expected blank line, got {block[i]!r}"
    i += 1
    assert block[i] == "Invention:", f"expected 'Invention:', got {block[i]!r}"
    i += 1
    if block[i].startswith("Base: "):
        take("Base")
    for label in ("Datacores", "Required Per Run", "Skills", "Time"):
        take(label)
    assert block[i] == "Probabilities:", f"expected 'Probabilities:', got {block[i]!r}"
    i += 1
    rep["header"] = cells(block[i])
    sep = cells(block[i + 1])
    assert len(sep) == len(rep["header"]), block[i + 1]
    assert all(re.fullmatch(r":?-+:?", c) for c in sep), block[i + 1]
    rows = [cells(ln) for ln in block[i + 2:]]
    for r in rows:
        assert len(r) == len(rep["header"]), f"bad row width: {r}"
        assert re.fullmatch(r"\d{1,3}\.\d\d", r[-4]), f"bad probability format: {r}"
    rep["rows"] = rows
    return rep


T2_HEADER = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADER = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]


def expected_rows(base, runs, skill, sciences=2):
    factor = 1 + sciences * skill / 30 + skill / 40
    out = []
    for name, mult, dr, dme, dte in DECRYPTORS:
        p = min(1.0, max(0.0, base * factor * (1 + mult / 100))) * 100
        out.append((name, p, runs + dr, 2 + dme, 4 + dte))
    return out


def assert_rows_match(actual, expected):
    """actual: list of [Decryptor, Probability, Runs, ME, TE]."""
    assert [r[0] for r in actual] == [e[0] for e in expected]
    for a, e in zip(actual, expected):
        assert float(a[1]) == pytest.approx(e[1], abs=0.0051), (a, e)
        assert [a[2], a[3], a[4]] == [str(e[2]), str(e[3]), str(e[4])], (a, e)


# --- Spec examples (exact) -----------------------------------------------------

BARRAGE_5 = [
    ["None", "49.58", "10", "2", "4"],
    ["Accelerant Decryptor", "59.50", "11", "4", "14"],
    ["Attainment Decryptor", "89.25", "14", "1", "8"],
    ["Augmentation Decryptor", "29.75", "19", "0", "6"],
    ["Optimized Attainment Decryptor", "94.21", "12", "3", "2"],
    ["Optimized Augmentation Decryptor", "44.63", "17", "4", "4"],
    ["Parity Decryptor", "74.38", "13", "3", "2"],
    ["Process Decryptor", "54.54", "10", "5", "10"],
    ["Symmetry Decryptor", "49.58", "12", "3", "12"],
]

BARRAGE_3 = [
    ["None", "43.35", "10", "2", "4"],
    ["Accelerant Decryptor", "52.02", "11", "4", "14"],
    ["Attainment Decryptor", "78.03", "14", "1", "8"],
    ["Augmentation Decryptor", "26.01", "19", "0", "6"],
    ["Optimized Attainment Decryptor", "82.37", "12", "3", "2"],
    ["Optimized Augmentation Decryptor", "39.02", "17", "4", "4"],
    ["Parity Decryptor", "65.03", "13", "3", "2"],
    ["Process Decryptor", "47.69", "10", "5", "10"],
    ["Symmetry Decryptor", "43.35", "12", "3", "12"],
]

PROTEUS_5 = [
    ["Intact Hull Section", "None", "37.92", "20", "2", "4"],
    ["Intact Hull Section", "Accelerant Decryptor", "45.50", "21", "4", "14"],
    ["Intact Hull Section", "Attainment Decryptor", "68.25", "24", "1", "8"],
    ["Intact Hull Section", "Augmentation Decryptor", "22.75", "29", "0", "6"],
    ["Intact Hull Section", "Optimized Attainment Decryptor", "72.04", "22", "3", "2"],
    ["Intact Hull Section", "Optimized Augmentation Decryptor", "34.13", "27", "4", "4"],
    ["Intact Hull Section", "Parity Decryptor", "56.88", "23", "3", "2"],
    ["Intact Hull Section", "Process Decryptor", "41.71", "20", "5", "10"],
    ["Intact Hull Section", "Symmetry Decryptor", "37.92", "22", "3", "12"],
    ["Malfunctioning Hull Section", "None", "30.63", "10", "2", "4"],
    ["Malfunctioning Hull Section", "Accelerant Decryptor", "36.75", "11", "4", "14"],
    ["Malfunctioning Hull Section", "Attainment Decryptor", "55.12", "14", "1", "8"],
    ["Malfunctioning Hull Section", "Augmentation Decryptor", "18.38", "19", "0", "6"],
    ["Malfunctioning Hull Section", "Optimized Attainment Decryptor", "58.19", "12", "3", "2"],
    ["Malfunctioning Hull Section", "Optimized Augmentation Decryptor", "27.56", "17", "4", "4"],
    ["Malfunctioning Hull Section", "Parity Decryptor", "45.94", "13", "3", "2"],
    ["Malfunctioning Hull Section", "Process Decryptor", "33.69", "10", "5", "10"],
    ["Malfunctioning Hull Section", "Symmetry Decryptor", "30.63", "12", "3", "12"],
    ["Wrecked Hull Section", "None", "20.42", "3", "2", "4"],
    ["Wrecked Hull Section", "Accelerant Decryptor", "24.50", "4", "4", "14"],
    ["Wrecked Hull Section", "Attainment Decryptor", "36.75", "7", "1", "8"],
    ["Wrecked Hull Section", "Augmentation Decryptor", "12.25", "12", "0", "6"],
    ["Wrecked Hull Section", "Optimized Attainment Decryptor", "38.79", "5", "3", "2"],
    ["Wrecked Hull Section", "Optimized Augmentation Decryptor", "18.38", "10", "4", "4"],
    ["Wrecked Hull Section", "Parity Decryptor", "30.63", "6", "3", "2"],
    ["Wrecked Hull Section", "Process Decryptor", "22.46", "3", "5", "10"],
    ["Wrecked Hull Section", "Symmetry Decryptor", "20.42", "5", "3", "12"],
]


def expect_barrage_header(rep):
    assert rep["ITEM"] == "Barrage L (12775)"
    assert rep["Group"] == "Charge > Advanced Autocannon Ammo"
    assert rep["Market Group"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large")
    assert rep["Tech Level"] == "Tech II"
    assert rep.get("Base") == "Nuclear L Blueprint (896)"
    assert rep["Datacores"] == "Datacore - Mechanical Engineering, Datacore - Nuclear Physics"
    assert rep["Required Per Run"] == "1"
    assert rep["Skills"] == "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics"
    assert rep["Time"] == "1135"
    assert rep["header"] == T2_HEADER


def expect_proteus_header(rep):
    assert rep["ITEM"] == "Proteus (29988)"
    assert rep["Group"] == "Ship > Strategic Cruiser"
    assert rep["Market Group"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente")
    assert rep["Tech Level"] == "Tech III"
    assert "Base" not in rep
    assert rep["Datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert rep["Required Per Run"] == "3"
    assert rep["Skills"] == "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    assert rep["Time"] == "60"
    assert rep["header"] == T3_HEADER


def test_barrage_skill_5():
    r = run("invention", "Barrage L", "--skill", "5")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert rep["rows"] == BARRAGE_5


def test_barrage_default_skill_is_5():
    r = run("invention", "Barrage L")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert rep["rows"] == BARRAGE_5


def test_barrage_skill_3():
    r = run("invention", "Barrage L", "--skill", "3")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert rep["rows"] == BARRAGE_3


def test_barrage_by_blueprint_name():
    r = run("invention", "Barrage L Blueprint", "--skill", "5")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert rep["rows"] == BARRAGE_5


def test_proteus_skill_5():
    r = run("invention", "Proteus", "--skill", "5")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_proteus_header(rep)
    assert rep["rows"] == PROTEUS_5


def test_proteus_by_blueprint_name_default_skill():
    r = run("invention", "Proteus Blueprint")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_proteus_header(rep)
    assert rep["rows"] == PROTEUS_5


def test_block_is_last_output():
    r = run("invention", "Barrage L")
    assert r.returncode == 0, r.stderr
    lines = [ln.rstrip() for ln in r.stdout.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    assert cells(lines[-1])[0] == "Symmetry Decryptor"
    assert lines[-1].startswith("| Symmetry Decryptor")


# --- Additional behaviour -------------------------------------------------------

@pytest.mark.parametrize("skill", [1, 2, 4])
def test_proteus_other_skill_levels(skill):
    r = run("invention", "Proteus", "--skill", str(skill))
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_proteus_header(rep)
    rows = rep["rows"]
    assert len(rows) == 27
    for idx, (quality, base, runs) in enumerate(RELICS):
        chunk = rows[idx * 9:(idx + 1) * 9]
        assert all(c[0] == f"{quality} Hull Section" for c in chunk), chunk
        assert_rows_match([c[1:] for c in chunk], expected_rows(base, runs, skill))


@pytest.mark.parametrize("skill", [1, 2, 4])
def test_barrage_other_skill_levels(skill):
    r = run("invention", "Barrage L", "--skill", str(skill))
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert_rows_match(rep["rows"], expected_rows(0.34, 10, skill))


def expect_blaster_header(rep):
    assert rep["ITEM"] == "Test Blaster II (990101)"
    assert rep["Group"] == "Testing > Test Advanced Widgets"
    assert rep["Market Group"] == "None"
    assert rep["Tech Level"] == "Tech II"
    assert rep.get("Base") == "Test Blaster I Blueprint (990102)"
    # case-insensitive alphabetical sort of datacores and skills
    assert rep["Datacores"] == "Datacore - Alpha Studies, datacore - zeta Studies"
    assert rep["Required Per Run"] == "2"
    assert rep["Skills"] == "Alpha Science, Test Encryption Methods, zeta Science"
    # 61 seconds rounds up to 2 minutes
    assert rep["Time"] == "2"
    assert rep["header"] == T2_HEADER


def test_synthetic_probability_clamped_at_100():
    # base 0.90 at skill 5 exceeds 100% for most decryptors -> clamped.
    r = run("invention", "Test Blaster II", "--skill", "5")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_blaster_header(rep)
    assert rep["rows"] == [
        ["None", "100.00", "1", "2", "4"],
        ["Accelerant Decryptor", "100.00", "2", "4", "14"],
        ["Attainment Decryptor", "100.00", "5", "1", "8"],
        ["Augmentation Decryptor", "78.75", "10", "0", "6"],
        ["Optimized Attainment Decryptor", "100.00", "3", "3", "2"],
        ["Optimized Augmentation Decryptor", "100.00", "8", "4", "4"],
        ["Parity Decryptor", "100.00", "4", "3", "2"],
        ["Process Decryptor", "100.00", "1", "5", "10"],
        ["Symmetry Decryptor", "100.00", "3", "3", "12"],
    ]


def test_synthetic_skill_1_by_blueprint_name():
    r = run("invention", "Test Blaster II Blueprint", "--skill", "1")
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_blaster_header(rep)
    rows = rep["rows"]
    assert rows[0] == ["None", "98.25", "1", "2", "4"]
    assert rows[3] == ["Augmentation Decryptor", "58.95", "10", "0", "6"]
    assert rows[8] == ["Symmetry Decryptor", "98.25", "3", "3", "12"]
    assert_rows_match(rows, expected_rows(0.90, 1, 1))


def test_recipe_command_still_works_alongside_invention():
    r = run("recipe", "Barrage L")
    assert r.returncode == 0, r.stderr
    assert "ITEM: Barrage L (12775)" in r.stdout
    assert "Recipe:" in r.stdout


def test_name_matching_is_case_sensitive():
    r = run("invention", "barrage l")
    assert "ITEM: Barrage L (12775)" not in r.stdout


@pytest.mark.parametrize("skill", ["0", "6"])
def test_skill_out_of_range_rejected(skill):
    r = run("invention", "Barrage L", "--skill", skill)
    assert r.returncode != 0
    assert "Probabilities:" not in r.stdout


# --- Optional: full SDE shipped with the task, if present ------------------------

real_sde = pytest.mark.skipif(
    not os.path.isfile(os.path.join(REAL_SDE, "invTypes.csv.bz2")),
    reason="full SDE not present",
)


@real_sde
def test_real_sde_barrage_skill_3():
    r = run("invention", "Barrage L", "--skill", "3", sde=REAL_SDE)
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_barrage_header(rep)
    assert rep["rows"] == BARRAGE_3


@real_sde
def test_real_sde_proteus():
    r = run("invention", "Proteus", sde=REAL_SDE)
    assert r.returncode == 0, r.stderr
    rep = parse(r.stdout)
    expect_proteus_header(rep)
    assert rep["rows"] == PROTEUS_5
