"""Acceptance tests for
`python industry.py invention <name> --sde <dir> [--skill <1-5>]`.

Only the public CLI is used. The SDE fixture lives in tests/acceptance/sde.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
ENTRY = ROOT / "industry.py"

DECRYPTORS = [
    # name, probability multiplier (%), runs, me, te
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


def run_cli(*args):
    proc = subprocess.run(
        [sys.executable, str(ENTRY), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    return proc


def run_invention(name, skill=None):
    args = ["invention", name, "--sde", str(SDE)]
    if skill is not None:
        args += ["--skill", str(skill)]
    proc = run_cli(*args)
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return proc.stdout


def block_lines(stdout):
    lines = [l.rstrip() for l in stdout.rstrip("\n").split("\n")]
    while lines and lines[-1].strip() == "":
        lines.pop()
    idx = None
    for i, l in enumerate(lines):
        if l.startswith("ITEM: "):
            idx = i
    assert idx is not None, f"no ITEM: line in output:\n{stdout}"
    return lines[idx:]


def cells(row):
    row = row.strip()
    assert row.startswith("|") and row.endswith("|"), row
    return [c.strip() for c in row[1:-1].split("|")]


def parse(stdout, tech3):
    block = block_lines(stdout)
    out = {}
    assert block[0].startswith("ITEM: ")
    out["item"] = block[0][len("ITEM: "):]
    assert block[1].startswith("Group: ")
    out["group"] = block[1][len("Group: "):]
    assert block[2].startswith("Market Group: ")
    out["market_group"] = block[2][len("Market Group: "):]
    assert block[3].startswith("Tech Level: ")
    out["tech"] = block[3][len("Tech Level: "):]
    assert block[4].strip() == ""
    assert block[5] == "Invention:"
    i = 6
    if not tech3:
        assert block[i].startswith("Base: "), block[i]
        out["base"] = block[i][len("Base: "):]
        i += 1
    else:
        assert not block[i].startswith("Base:"), "Tech III must not have a Base line"
    labels = ["Datacores", "Required Per Run", "Skills", "Time"]
    for label in labels:
        prefix = label + ": "
        assert block[i].startswith(prefix), (label, block[i])
        out[label] = block[i][len(prefix):]
        i += 1
    assert block[i] == "Probabilities:", block[i]
    i += 1
    header = cells(block[i])
    expected_header = ["Decryptor", "Probability", "Runs", "ME", "TE"]
    if tech3:
        expected_header = ["Invented From"] + expected_header
    assert header == expected_header
    sep = cells(block[i + 1])
    assert len(sep) == len(expected_header)
    assert all(re.fullmatch(r":?-+:?", c) for c in sep), block[i + 1]
    rows = [tuple(cells(r)) for r in block[i + 2:]]
    for r in rows:
        assert len(r) == len(expected_header), r
        assert re.fullmatch(r"\d{1,3}\.\d\d", r[-4]), r
        for c in r[-3:]:
            assert re.fullmatch(r"-?\d+", c), r
    out["rows"] = rows
    return out


def expected_rows(base, runs, skill, relic=None):
    """Compute expected rows (probability as float percent, not formatted)."""
    rows = []
    for name, mult, dr, dme, dte in DECRYPTORS:
        science = 2 * skill  # every product in these tests needs two science skills
        p = base * (1 + science / 30 + skill / 40) * (1 + mult / 100)
        p = min(1.0, max(0.0, p)) * 100
        row = (name, p, runs + dr, 2 + dme, 4 + dte)
        rows.append(((relic,) if relic else ()) + row)
    return rows


def assert_rows_match(actual, expected):
    assert len(actual) == len(expected)
    for a, e in zip(actual, expected):
        n = len(e)
        assert a[: n - 4] == tuple(e[: n - 4]), (a, e)
        assert float(a[n - 4]) == pytest.approx(e[n - 4], abs=0.0051), (a, e)
        assert tuple(int(x) for x in a[n - 3:]) == tuple(e[n - 3:]), (a, e)


# ---------------------------------------------------------------------------
# Spec examples (exact)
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


def check_barrage_header(r):
    assert r["item"] == "Barrage L (12775)"
    assert r["group"] == "Charge > Advanced Autocannon Ammo"
    assert r["market_group"] == (
        "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large"
    )
    assert r["tech"] == "Tech II"
    assert r["base"] == "Nuclear L Blueprint (896)"
    assert r["Datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Nuclear Physics"
    )
    assert r["Required Per Run"] == "1"
    assert r["Skills"] == (
        "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics"
    )
    assert r["Time"] == "1135"


@pytest.mark.parametrize("name", ["Barrage L", "Barrage L Blueprint"])
def test_barrage_l_skill5(name):
    r = parse(run_invention(name, 5), tech3=False)
    check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL5


def test_barrage_l_skill_defaults_to_5():
    r = parse(run_invention("Barrage L"), tech3=False)
    check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL5


def test_barrage_l_skill3():
    r = parse(run_invention("Barrage L", 3), tech3=False)
    check_barrage_header(r)
    assert r["rows"] == BARRAGE_SKILL3


def test_barrage_l_skill1():
    r = parse(run_invention("Barrage L Blueprint", 1), tech3=False)
    check_barrage_header(r)
    assert_rows_match(r["rows"], expected_rows(0.34, 10, 1))
    assert r["rows"][0][1] == "37.12"


PROTEUS_SKILL5 = [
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


def check_proteus_header(r):
    assert r["item"] == "Proteus (29988)"
    assert r["group"] == "Ship > Strategic Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente"
    )
    assert r["tech"] == "Tech III"
    assert "base" not in r
    assert r["Datacores"] == (
        "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    )
    assert r["Required Per Run"] == "3"
    assert r["Skills"] == (
        "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    )
    assert r["Time"] == "60"


@pytest.mark.parametrize("name", ["Proteus", "Proteus Blueprint"])
def test_proteus_tech3_skill5(name):
    r = parse(run_invention(name, 5), tech3=True)
    check_proteus_header(r)
    assert r["rows"] == PROTEUS_SKILL5


def test_proteus_tech3_skill1():
    r = parse(run_invention("Proteus", 1), tech3=True)
    check_proteus_header(r)
    expected = (
        expected_rows(0.26, 20, 1, "Intact Hull Section")
        + expected_rows(0.21, 10, 1, "Malfunctioning Hull Section")
        + expected_rows(0.14, 3, 1, "Wrecked Hull Section")
    )
    assert_rows_match(r["rows"], expected)


# ---------------------------------------------------------------------------
# Additional products from the SDE
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Ishtar", "Ishtar Blueprint"])
def test_tech2_ship_ishtar(name):
    r = parse(run_invention(name, 4), tech3=False)
    assert r["item"] == "Ishtar (12005)"
    assert r["group"] == "Ship > Heavy Assault Cruiser"
    assert r["market_group"] == (
        "Ships > Cruisers > Advanced Cruisers > Heavy Assault Cruisers > Gallente"
    )
    assert r["tech"] == "Tech II"
    assert r["base"] == "Vexor Blueprint (971)"
    assert r["Datacores"] == (
        "Datacore - Gallentean Starship Engineering, Datacore - Mechanical Engineering"
    )
    assert r["Required Per Run"] == "8"
    assert r["Skills"] == (
        "Gallente Encryption Methods, Gallente Starship Engineering, Mechanical Engineering"
    )
    assert r["Time"] == "2135"
    # base probability 0.26 from industryActivityProbabilities, 1 invented run
    assert_rows_match(r["rows"], expected_rows(0.26, 1, 4))


def test_tech2_time_rounded_up():
    # Entosis Link I Blueprint invention takes 68000 s = 1133.33 min -> 1134
    r = parse(run_invention("Entosis Link II", 2), tech3=False)
    assert r["item"] == "Entosis Link II (34595)"
    assert r["group"] == "Module > Entosis Link"
    assert r["market_group"] == (
        "Ship Equipment > Scanning Equipment > Entosis Links"
    )
    assert r["tech"] == "Tech II"
    assert r["base"] == "Entosis Link I Blueprint (34594)"
    assert r["Datacores"] == (
        "Datacore - Electronic Engineering, Datacore - Graviton Physics"
    )
    assert r["Required Per Run"] == "3"
    assert r["Skills"] == (
        "Electronic Engineering, Graviton Physics, Sleeper Encryption Methods"
    )
    assert r["Time"] == "1134"
    assert_rows_match(r["rows"], expected_rows(0.34, 10, 2))


@pytest.mark.parametrize(
    "name",
    ["Loki Core - Augmented Nuclear Reactor", "Loki Core - Augmented Nuclear Reactor Blueprint"],
)
def test_tech3_subsystem(name):
    r = parse(run_invention(name, 5), tech3=True)
    assert r["item"] == "Loki Core - Augmented Nuclear Reactor (45632)"
    assert r["group"] == "Subsystem > Core Subsystem"
    assert r["market_group"] == (
        "Ship and Module Modifications > Subsystems > Minmatar Subsystems"
        " > Minmatar Core Subsystems"
    )
    assert r["tech"] == "Tech III"
    assert r["Datacores"] == (
        "Datacore - Core Subsystems Engineering, Datacore - Quantum Physics"
    )
    assert r["Required Per Run"] == "3"
    assert r["Skills"] == (
        "Core Subsystem Technology, Quantum Physics, Sleeper Encryption Methods"
    )
    assert r["Time"] == "60"
    expected = (
        expected_rows(0.26, 20, 5, "Intact Power Cores")
        + expected_rows(0.21, 10, 5, "Malfunctioning Power Cores")
        + expected_rows(0.14, 3, 5, "Wrecked Power Cores")
    )
    assert_rows_match(r["rows"], expected)


# ---------------------------------------------------------------------------
# Output shape / determinism / compatibility
# ---------------------------------------------------------------------------

def test_block_is_last_in_output():
    out = run_invention("Barrage L", 5)
    last = [l for l in out.rstrip("\n").split("\n") if l.strip()][-1]
    assert cells(last) == ["Symmetry Decryptor", "49.58", "12", "3", "12"]


def test_tech3_block_is_last_in_output():
    out = run_invention("Proteus", 5)
    last = [l for l in out.rstrip("\n").split("\n") if l.strip()][-1]
    assert cells(last) == [
        "Wrecked Hull Section", "Symmetry Decryptor", "20.42", "5", "3", "12",
    ]


def test_invention_output_is_deterministic():
    a = block_lines(run_invention("Proteus", 4))
    b = block_lines(run_invention("Proteus", 4))
    assert a == b


def test_recipe_command_still_works():
    proc = run_cli("recipe", "Barrage L", "--sde", str(SDE))
    assert proc.returncode == 0, proc.stderr
    assert "ITEM: Barrage L (12775)" in proc.stdout
    assert "Activity: Manufacturing" in proc.stdout
