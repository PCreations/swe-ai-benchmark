"""Acceptance tests for `python industry.py invention <name> --sde <dir> [--skill N]`.

Uses only the public CLI. The SDE fixture lives in tests/acceptance/sde.
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")

DECRYPTORS = {
    # name: (probability multiplier %, runs, me, te)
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
# "None" first, then by name -- matches the canonical spec examples.
DECRYPTOR_ORDER = ["None"] + sorted((d for d in DECRYPTORS if d != "None"), key=str.lower)
RELICS = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]

T2_HEADERS = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADERS = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]


def run_invention(name, *extra, sde=SDE):
    return subprocess.run(
        [sys.executable, ENTRY, "invention", name, "--sde", sde, *extra],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def cells(line):
    r = line.strip()
    assert r.startswith("|") and r.endswith("|"), f"Bad table row {line!r}"
    return [c.strip() for c in r[1:-1].split("|")]


def parse_block(stdout):
    lines = [l.rstrip() for l in stdout.rstrip().splitlines()]
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, f"No ITEM line in output:\n{stdout}"
    block = lines[starts[-1]:]
    header = block[:4]
    assert block[4] == "", f"Expected blank line after Tech Level, got {block[4]!r}"
    assert block[5] == "Invention:"
    idx = block.index("Probabilities:")
    info = block[6:idx]
    table = block[idx + 1:]
    assert len(table) >= 2, "Probabilities table missing"
    head = cells(table[0])
    sep = table[1].strip()
    assert sep.startswith("|") and sep.endswith("|")
    assert set(sep) <= set("|:- "), f"Bad separator {sep!r}"
    rows = [cells(r) for r in table[2:]]
    for r in rows:
        assert len(r) == len(head), r
    return header, info, head, rows


def ok(name, *extra):
    res = run_invention(name, *extra)
    assert res.returncode == 0, res.stderr
    return parse_block(res.stdout)


def expected_prob(base, n_science, skill, mult):
    p = base * (1 + n_science * skill / 30 + skill / 40) * (1 + mult / 100)
    return max(0.0, min(1.0, p)) * 100


def check_prob_cell(cell, expected):
    parts = cell.split(".")
    assert len(parts) == 2 and len(parts[1]) == 2 and parts[0].isdigit(), (
        f"Probability not formatted with two decimals: {cell!r}"
    )
    assert float(cell) == pytest.approx(expected, abs=0.0051)


# ---------------------------------------------------------------- spec examples

BARRAGE_HEADER = [
    "ITEM: Barrage L (12775)",
    "Group: Charge > Advanced Autocannon Ammo",
    "Market Group: Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
    "Tech Level: Tech II",
]
BARRAGE_INFO = [
    "Base: Nuclear L Blueprint (896)",
    "Datacores: Datacore - Mechanical Engineering, Datacore - Nuclear Physics",
    "Required Per Run: 1",
    "Skills: Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics",
    "Time: 1135",
]
BARRAGE_SKILL5 = [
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
BARRAGE_SKILL3 = [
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


def test_barrage_l_skill5_exact():
    header, info, head, rows = ok("Barrage L", "--skill", "5")
    assert header == BARRAGE_HEADER
    assert info == BARRAGE_INFO
    assert head == T2_HEADERS
    assert rows == BARRAGE_SKILL5


def test_barrage_l_skill3_exact():
    header, info, head, rows = ok("Barrage L", "--skill", "3")
    assert header == BARRAGE_HEADER
    assert info == BARRAGE_INFO
    assert head == T2_HEADERS
    assert rows == BARRAGE_SKILL3


def test_barrage_l_default_skill_is_5():
    _, _, _, rows = ok("Barrage L")
    assert rows == BARRAGE_SKILL5


def test_barrage_l_blueprint_name_resolves_to_product():
    assert ok("Barrage L Blueprint", "--skill", "5") == ok("Barrage L", "--skill", "5")


def test_barrage_l_exact_table_text():
    res = run_invention("Barrage L", "--skill", "5")
    assert res.returncode == 0, res.stderr
    tail = [l.rstrip() for l in res.stdout.rstrip().splitlines()][-11:]
    assert tail[0] == "| Decryptor                       | Probability | Runs | ME | TE |"
    assert tail[1] == "|---------------------------------|-------------|------|----|----|"
    assert tail[2] == "| None                            | 49.58       | 10   | 2  | 4  |"
    assert tail[7] == "| Optimized Augmentation Decryptor| 44.63       | 17   | 4  | 4  |"


def test_barrage_l_skill1():
    _, _, _, rows = ok("Barrage L", "--skill", "1")
    assert [r[0] for r in rows] == DECRYPTOR_ORDER
    for r in rows:
        mult, dr, dme, dte = DECRYPTORS[r[0]]
        check_prob_cell(r[1], expected_prob(0.34, 2, 1, mult))
        assert r[2:] == [str(10 + dr), str(2 + dme), str(4 + dte)]


PROTEUS_HEADER = [
    "ITEM: Proteus (29988)",
    "Group: Ship > Strategic Cruiser",
    "Market Group: Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente",
    "Tech Level: Tech III",
]
PROTEUS_INFO = [
    "Datacores: Datacore - Mechanical Engineering, Datacore - Plasma Physics",
    "Required Per Run: 3",
    "Skills: Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods",
    "Time: 60",
]
PROTEUS_SKILL5 = [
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


def test_proteus_skill5_exact():
    header, info, head, rows = ok("Proteus", "--skill", "5")
    assert header == PROTEUS_HEADER
    assert info == PROTEUS_INFO  # no Base line for Tech III
    assert head == T3_HEADERS
    assert rows == PROTEUS_SKILL5


def test_proteus_table_header_text():
    res = run_invention("Proteus")
    assert res.returncode == 0, res.stderr
    lines = [l.rstrip() for l in res.stdout.rstrip().splitlines()]
    i = lines.index("Probabilities:")
    assert lines[i + 1] == (
        "| Invented From                | Decryptor                       "
        "| Probability | Runs | ME | TE |"
    )
    assert lines[i + 2] == (
        "|------------------------------|---------------------------------"
        "|-------------|------|----|----|"
    )
    assert len(lines) == i + 3 + 27


def test_proteus_blueprint_name_resolves_to_product():
    assert ok("Proteus Blueprint") == ok("Proteus")


def test_proteus_skill2():
    _, _, _, rows = ok("Proteus", "--skill", "2")
    expected_order = [
        (f"{q} Hull Section", d) for q, _, _ in RELICS for d in DECRYPTOR_ORDER
    ]
    assert [(r[0], r[1]) for r in rows] == expected_order
    bases = {f"{q} Hull Section": (c, n) for q, c, n in RELICS}
    for r in rows:
        chance, runs = bases[r[0]]
        mult, dr, dme, dte = DECRYPTORS[r[1]]
        check_prob_cell(r[2], expected_prob(chance, 2, 2, mult))
        assert r[3:] == [str(runs + dr), str(2 + dme), str(4 + dte)]


# ---------------------------------------------------------------- other items

def check_t2(name, header, base, datacores, per_run, skills, minutes,
             base_prob, base_runs, skill=5):
    h, info, head, rows = ok(name, "--skill", str(skill))
    assert h == header
    assert info == [
        f"Base: {base}",
        f"Datacores: {datacores}",
        f"Required Per Run: {per_run}",
        f"Skills: {skills}",
        f"Time: {minutes}",
    ]
    assert head == T2_HEADERS
    assert [r[0] for r in rows] == DECRYPTOR_ORDER
    for r in rows:
        mult, dr, dme, dte = DECRYPTORS[r[0]]
        check_prob_cell(r[1], expected_prob(base_prob, 2, skill, mult))
        assert r[2:] == [str(base_runs + dr), str(2 + dme), str(4 + dte)]


def test_ishtar_t2_ship():
    check_t2(
        "Ishtar",
        [
            "ITEM: Ishtar (12005)",
            "Group: Ship > Heavy Assault Cruiser",
            "Market Group: Ships > Cruisers > Advanced Cruisers > Heavy Assault Cruisers > Gallente",
            "Tech Level: Tech II",
        ],
        "Vexor Blueprint (971)",
        "Datacore - Gallentean Starship Engineering, Datacore - Mechanical Engineering",
        8,
        "Gallente Encryption Methods, Gallente Starship Engineering, Mechanical Engineering",
        2135,
        0.26,
        1,
    )


def test_hammerhead_ii_by_blueprint_skill4():
    check_t2(
        "Hammerhead II Blueprint",
        [
            "ITEM: Hammerhead II (2185)",
            "Group: Drone > Combat Drone",
            "Market Group: Drones > Combat Drones > Medium Scout Drones",
            "Tech Level: Tech II",
        ],
        "Hammerhead I Blueprint (2184)",
        "Datacore - Electronic Engineering, Datacore - Graviton Physics",
        2,
        "Electronic Engineering, Gallente Encryption Methods, Graviton Physics",
        265,
        0.34,
        10,
        skill=4,
    )


def test_t3_subsystem():
    h, info, head, rows = ok("Proteus Defensive - Covert Reconfiguration", "--skill", "4")
    assert h == [
        "ITEM: Proteus Defensive - Covert Reconfiguration (45592)",
        "Group: Subsystem > Defensive Subsystem",
        "Market Group: Ship and Module Modifications > Subsystems > Gallente Subsystems > Gallente Defensive Subsystems",
        "Tech Level: Tech III",
    ]
    assert info == [
        "Datacores: Datacore - Defensive Subsystems Engineering, Datacore - Hydromagnetic Physics",
        "Required Per Run: 3",
        "Skills: Defensive Subsystem Technology, Hydromagnetic Physics, Sleeper Encryption Methods",
        "Time: 60",
    ]
    assert head == T3_HEADERS
    assert [(r[0], r[1]) for r in rows] == [
        (f"{q} Armor Nanobot", d) for q, _, _ in RELICS for d in DECRYPTOR_ORDER
    ]
    bases = {f"{q} Armor Nanobot": (c, n) for q, c, n in RELICS}
    for r in rows:
        chance, runs = bases[r[0]]
        mult, dr, dme, dte = DECRYPTORS[r[1]]
        check_prob_cell(r[2], expected_prob(chance, 2, 4, mult))
        assert r[3:] == [str(runs + dr), str(2 + dme), str(4 + dte)]


def test_output_is_deterministic():
    a, b = run_invention("Proteus"), run_invention("Proteus")
    assert a.returncode == 0 and b.returncode == 0, a.stderr
    assert parse_block(a.stdout) == parse_block(b.stdout)
    assert a.stdout == b.stdout


def test_recipe_command_still_works():
    res = subprocess.run(
        [sys.executable, ENTRY, "recipe", "Barrage L", "--sde", SDE],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert res.returncode == 0, res.stderr
    assert "ITEM: Barrage L (12775)" in res.stdout
