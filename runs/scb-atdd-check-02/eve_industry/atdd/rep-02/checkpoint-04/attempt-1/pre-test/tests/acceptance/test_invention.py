"""Acceptance tests for the `invention` command (Tech II invention and
Tech III reverse engineering)."""
import re

import pytest

from conftest import SDE_DIR, parse_block, run_cli

T2_HEAD = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEAD = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]

# name -> (probability multiplier %, runs, ME, TE)
DECRYPTORS = {
    "None": (0, 0, 0, 0),
    "Accelerant Decryptor": (20, 1, 2, 10),
    "Attainment Decryptor": (80, 4, -1, 4),
    "Augmentation Decryptor": (-40, 9, -2, 2),
    "Optimized Attainment Decryptor": (90, 2, 1, -2),
    "Optimized Augmentation Decryptor": (-10, 7, 2, 0),
    "Parity Decryptor": (50, 3, 1, -2),
    "Process Decryptor": (10, 0, 3, 6),
    "Symmetry Decryptor": (0, 2, 1, 8),
}
# "None" first, then decryptors alphabetically -- as shown in the spec examples.
DECRYPTOR_ORDER = ["None"] + sorted((d for d in DECRYPTORS if d != "None"), key=str.lower)


def invention(*args):
    proc = run_cli("invention", *args, "--sde", str(SDE_DIR))
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return proc.stdout


def invention_block(*args):
    return parse_block(invention(*args))


def last_lines(stdout, n):
    lines = [l.rstrip() for l in stdout.rstrip().splitlines()]
    return lines[-n:]


def norm(lines):
    """Normalise whitespace inside table rows for comparison."""
    out = []
    for l in lines:
        l = l.rstrip()
        if l.lstrip().startswith("|"):
            parts = l.strip().split("|")
            if all(re.fullmatch(r"\s*:?-+:?\s*", p) for p in parts[1:-1]):
                out.append("SEP:%d" % (len(parts) - 2))
                continue
            l = "|" + "|".join(p.strip() for p in parts[1:-1]) + "|"
        out.append(l)
    return out


# ---------------------------------------------------------------------------
# Spec examples, verbatim
# ---------------------------------------------------------------------------

BARRAGE_5 = """\
ITEM: Barrage L (12775)
Group: Charge > Advanced Autocannon Ammo
Market Group: Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large
Tech Level: Tech II

Invention:
Base: Nuclear L Blueprint (896)
Datacores: Datacore - Mechanical Engineering, Datacore - Nuclear Physics
Required Per Run: 1
Skills: Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics
Time: 1135
Probabilities:
| Decryptor                       | Probability | Runs | ME | TE |
|---------------------------------|-------------|------|----|----|
| None                            | 49.58       | 10   | 2  | 4  |
| Accelerant Decryptor            | 59.50       | 11   | 4  | 14 |
| Attainment Decryptor            | 89.25       | 14   | 1  | 8  |
| Augmentation Decryptor          | 29.75       | 19   | 0  | 6  |
| Optimized Attainment Decryptor  | 94.21       | 12   | 3  | 2  |
| Optimized Augmentation Decryptor| 44.63       | 17   | 4  | 4  |
| Parity Decryptor                | 74.38       | 13   | 3  | 2  |
| Process Decryptor               | 54.54       | 10   | 5  | 10 |
| Symmetry Decryptor              | 49.58       | 12   | 3  | 12 |
"""

BARRAGE_3 = """\
ITEM: Barrage L (12775)
Group: Charge > Advanced Autocannon Ammo
Market Group: Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large
Tech Level: Tech II

Invention:
Base: Nuclear L Blueprint (896)
Datacores: Datacore - Mechanical Engineering, Datacore - Nuclear Physics
Required Per Run: 1
Skills: Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics
Time: 1135
Probabilities:
| Decryptor                       | Probability | Runs | ME | TE |
|---------------------------------|-------------|------|----|----|
| None                            | 43.35       | 10   | 2  | 4  |
| Accelerant Decryptor            | 52.02       | 11   | 4  | 14 |
| Attainment Decryptor            | 78.03       | 14   | 1  | 8  |
| Augmentation Decryptor          | 26.01       | 19   | 0  | 6  |
| Optimized Attainment Decryptor  | 82.37       | 12   | 3  | 2  |
| Optimized Augmentation Decryptor| 39.02       | 17   | 4  | 4  |
| Parity Decryptor                | 65.03       | 13   | 3  | 2  |
| Process Decryptor               | 47.69       | 10   | 5  | 10 |
| Symmetry Decryptor              | 43.35       | 12   | 3  | 12 |
"""

PROTEUS_5 = """\
ITEM: Proteus (29988)
Group: Ship > Strategic Cruiser
Market Group: Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente
Tech Level: Tech III

Invention:
Datacores: Datacore - Mechanical Engineering, Datacore - Plasma Physics
Required Per Run: 3
Skills: Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods
Time: 60
Probabilities:
| Invented From                | Decryptor                       | Probability | Runs | ME | TE |
|------------------------------|---------------------------------|-------------|------|----|----|
| Intact Hull Section          | None                            | 37.92       | 20   | 2  | 4  |
| Intact Hull Section          | Accelerant Decryptor            | 45.50       | 21   | 4  | 14 |
| Intact Hull Section          | Attainment Decryptor            | 68.25       | 24   | 1  | 8  |
| Intact Hull Section          | Augmentation Decryptor          | 22.75       | 29   | 0  | 6  |
| Intact Hull Section          | Optimized Attainment Decryptor  | 72.04       | 22   | 3  | 2  |
| Intact Hull Section          | Optimized Augmentation Decryptor| 34.13       | 27   | 4  | 4  |
| Intact Hull Section          | Parity Decryptor                | 56.88       | 23   | 3  | 2  |
| Intact Hull Section          | Process Decryptor               | 41.71       | 20   | 5  | 10 |
| Intact Hull Section          | Symmetry Decryptor              | 37.92       | 22   | 3  | 12 |
| Malfunctioning Hull Section  | None                            | 30.63       | 10   | 2  | 4  |
| Malfunctioning Hull Section  | Accelerant Decryptor            | 36.75       | 11   | 4  | 14 |
| Malfunctioning Hull Section  | Attainment Decryptor            | 55.12       | 14   | 1  | 8  |
| Malfunctioning Hull Section  | Augmentation Decryptor          | 18.38       | 19   | 0  | 6  |
| Malfunctioning Hull Section  | Optimized Attainment Decryptor  | 58.19       | 12   | 3  | 2  |
| Malfunctioning Hull Section  | Optimized Augmentation Decryptor| 27.56       | 17   | 4  | 4  |
| Malfunctioning Hull Section  | Parity Decryptor                | 45.94       | 13   | 3  | 2  |
| Malfunctioning Hull Section  | Process Decryptor               | 33.69       | 10   | 5  | 10 |
| Malfunctioning Hull Section  | Symmetry Decryptor              | 30.63       | 12   | 3  | 12 |
| Wrecked Hull Section         | None                            | 20.42       | 3    | 2  | 4  |
| Wrecked Hull Section         | Accelerant Decryptor            | 24.50       | 4    | 4  | 14 |
| Wrecked Hull Section         | Attainment Decryptor            | 36.75       | 7    | 1  | 8  |
| Wrecked Hull Section         | Augmentation Decryptor          | 12.25       | 12   | 0  | 6  |
| Wrecked Hull Section         | Optimized Attainment Decryptor  | 38.79       | 5    | 3  | 2  |
| Wrecked Hull Section         | Optimized Augmentation Decryptor| 18.38       | 10   | 4  | 4  |
| Wrecked Hull Section         | Parity Decryptor                | 30.63       | 6    | 3  | 2  |
| Wrecked Hull Section         | Process Decryptor               | 22.46       | 3    | 5  | 10 |
| Wrecked Hull Section         | Symmetry Decryptor              | 20.42       | 5    | 3  | 12 |
"""

SPEC_CASES = [
    ("Barrage L", ["--skill", "5"], BARRAGE_5),
    ("Barrage L Blueprint", ["--skill", "5"], BARRAGE_5),
    ("Barrage L", [], BARRAGE_5),  # default skill is 5
    ("Barrage L", ["--skill", "3"], BARRAGE_3),
    ("Barrage L Blueprint", ["--skill", "3"], BARRAGE_3),
    ("Proteus", ["--skill", "5"], PROTEUS_5),
    ("Proteus Blueprint", [], PROTEUS_5),
]


@pytest.mark.parametrize(
    "name,extra,expected", SPEC_CASES,
    ids=[f"{n}{' ' + ' '.join(e) if e else ''}" for n, e, _ in SPEC_CASES],
)
def test_spec_examples_block_ends_output(name, extra, expected):
    out = invention(name, *extra)
    exp_lines = expected.rstrip("\n").splitlines()
    got = last_lines(out, len(exp_lines))
    assert norm(got) == norm(exp_lines), "\n".join(got)


def test_skill_option_after_sde():
    proc = run_cli("invention", "Barrage L", "--sde", str(SDE_DIR), "--skill", "3")
    assert proc.returncode == 0, proc.stderr
    exp_lines = BARRAGE_3.rstrip("\n").splitlines()
    assert norm(last_lines(proc.stdout, len(exp_lines))) == norm(exp_lines)


def test_output_is_deterministic():
    assert invention("Proteus", "--skill", "4") == invention("Proteus", "--skill", "4")


# ---------------------------------------------------------------------------
# Additional products, checked against the formula
# ---------------------------------------------------------------------------

def expected_prob(base, skill, n_science, mult):
    p = base * (1 + n_science * skill / 30 + skill / 40) * (1 + mult / 100)
    return min(max(p, 0.0), 1.0) * 100


def check_prob(cell, expected):
    assert re.fullmatch(r"\d{1,3}\.\d\d", cell), cell
    assert abs(float(cell) - expected) <= 0.0051, (cell, expected)


EXTRA_T2 = {
    "Ishtar": {
        "ITEM": "Ishtar (12005)",
        "Group": "Ship > Heavy Assault Cruiser",
        "Market Group": "Ships > Cruisers > Advanced Cruisers > Heavy Assault Cruisers > Gallente",
        "Base": "Vexor Blueprint (971)",
        "Datacores": "Datacore - Gallentean Starship Engineering, Datacore - Mechanical Engineering",
        "Required Per Run": "8",
        "Skills": "Gallente Encryption Methods, Gallente Starship Engineering, Mechanical Engineering",
        "Time": "2135",
        "base": 0.26,
        "runs": 1,
    },
    "Damage Control II": {
        "ITEM": "Damage Control II (2048)",
        "Group": "Module > Damage Control",
        "Market Group": "Ship Equipment > Hull & Armor > Damage Controls",
        "Base": "Damage Control I Blueprint (2047)",
        "Datacores": "Datacore - Molecular Engineering, Datacore - Nanite Engineering",
        "Required Per Run": "2",
        "Skills": "Gallente Encryption Methods, Molecular Engineering, Nanite Engineering",
        "Time": "230",
        "base": 0.34,
        "runs": 10,
    },
}

T2_QUERIES = [
    ("Ishtar", "Ishtar", "5"),
    ("Ishtar Blueprint", "Ishtar", "2"),
    ("Damage Control II", "Damage Control II", "1"),
    ("Damage Control II Blueprint", "Damage Control II", "4"),
]


@pytest.mark.parametrize("query,product,skill", T2_QUERIES,
                         ids=[f"{q}-skill{s}" for q, _, s in T2_QUERIES])
def test_tech2_block(query, product, skill):
    exp = EXTRA_T2[product]
    block = invention_block(query, "--skill", skill)
    h = block["header"]
    assert list(h.keys()) == [
        "ITEM", "Group", "Market Group", "Tech Level", "Invention", "Base",
        "Datacores", "Required Per Run", "Skills", "Time", "Probabilities",
    ]
    assert h["Tech Level"] == "Tech II"
    assert h["Invention"] == "" and h["Probabilities"] == ""
    for key in ["ITEM", "Group", "Market Group", "Base", "Datacores",
                "Required Per Run", "Skills", "Time"]:
        assert h[key] == exp[key], f"{key}: {h[key]!r} != {exp[key]!r}"

    assert block["table_head"] == T2_HEAD
    assert len(block["table_sep"]) == 5
    assert all(re.fullmatch(r":?-+:?", c) for c in block["table_sep"])

    rows = block["rows"]
    assert [r[0] for r in rows] == DECRYPTOR_ORDER
    lvl = int(skill)
    for r in rows:
        mult, dr, dme, dte = DECRYPTORS[r[0]]
        check_prob(r[1], expected_prob(exp["base"], lvl, 2, mult))
        assert r[2:] == [str(exp["runs"] + dr), str(2 + dme), str(4 + dte)], r


def test_blank_line_before_invention():
    block = invention_block("Ishtar")
    lines = [l.strip() for l in block["lines"]]
    idx = lines.index("Invention:")
    assert lines[idx - 1] == ""
    assert lines[idx - 2] == "Tech Level: Tech II"
    assert lines[idx + 1].startswith("Base: ")


EXTRA_T3 = {
    "Proteus Core - Augmented Fusion Reactor": {
        "ITEM": "Proteus Core - Augmented Fusion Reactor (45629)",
        "Group": "Subsystem > Core Subsystem",
        "Market Group": "Ship and Module Modifications > Subsystems > Gallente Subsystems > Gallente Core Subsystems",
        "Datacores": "Datacore - Core Subsystems Engineering, Datacore - Quantum Physics",
        "Required Per Run": "3",
        "Skills": "Core Subsystem Technology, Quantum Physics, Sleeper Encryption Methods",
        "Time": "60",
        "relics": [
            ("Intact Power Cores", 0.26, 20),
            ("Malfunctioning Power Cores", 0.21, 10),
            ("Wrecked Power Cores", 0.14, 3),
        ],
    },
    "Hecate": {
        "ITEM": "Hecate (35683)",
        "Group": "Ship > Tactical Destroyer",
        "Market Group": "Ships > Destroyers > Advanced Destroyers > Tactical Destroyers > Gallente",
        "Datacores": "Datacore - Mechanical Engineering, Datacore - Plasma Physics",
        "Required Per Run": "3",
        "Skills": "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods",
        "Time": "60",
        "relics": [
            ("Small Intact Hull Section", 0.26, 20),
            ("Small Malfunctioning Hull Section", 0.21, 10),
            ("Small Wrecked Hull Section", 0.14, 3),
        ],
    },
}

T3_QUERIES = [
    ("Proteus Core - Augmented Fusion Reactor", "Proteus Core - Augmented Fusion Reactor", "5"),
    ("Proteus Core - Augmented Fusion Reactor Blueprint", "Proteus Core - Augmented Fusion Reactor", "1"),
    ("Hecate", "Hecate", "3"),
]


@pytest.mark.parametrize("query,product,skill", T3_QUERIES,
                         ids=[f"{q}-skill{s}" for q, _, s in T3_QUERIES])
def test_tech3_block(query, product, skill):
    exp = EXTRA_T3[product]
    block = invention_block(query, "--skill", skill)
    h = block["header"]
    assert list(h.keys()) == [
        "ITEM", "Group", "Market Group", "Tech Level", "Invention",
        "Datacores", "Required Per Run", "Skills", "Time", "Probabilities",
    ]
    assert h["Tech Level"] == "Tech III"
    for key in ["ITEM", "Group", "Market Group", "Datacores",
                "Required Per Run", "Skills", "Time"]:
        assert h[key] == exp[key], f"{key}: {h[key]!r} != {exp[key]!r}"

    assert block["table_head"] == T3_HEAD
    assert len(block["table_sep"]) == 6
    rows = block["rows"]
    assert len(rows) == 3 * len(DECRYPTORS)

    lvl = int(skill)
    by_relic = {}
    for r in rows:
        by_relic.setdefault(r[0], []).append(r)
    assert set(by_relic) == {name for name, _, _ in exp["relics"]}
    for relic, base, runs in exp["relics"]:
        rrows = by_relic[relic]
        assert [r[1] for r in rrows] == DECRYPTOR_ORDER
        for r in rrows:
            mult, dr, dme, dte = DECRYPTORS[r[1]]
            check_prob(r[2], expected_prob(base, lvl, 2, mult))
            assert r[3:] == [str(runs + dr), str(2 + dme), str(4 + dte)], r


def test_tech3_relic_order_intact_malfunctioning_wrecked():
    rows = invention_block("Proteus Core - Augmented Fusion Reactor")["rows"]
    relics = []
    for r in rows:
        if r[0] not in relics:
            relics.append(r[0])
    assert relics == ["Intact Power Cores", "Malfunctioning Power Cores",
                      "Wrecked Power Cores"]


def test_probabilities_within_percentage_bounds():
    for name in ["Barrage L", "Damage Control II", "Proteus"]:
        rows = invention_block(name, "--skill", "5")["rows"]
        for r in rows:
            p = float(r[-4])
            assert 0.0 <= p <= 100.0
