"""Acceptance tests for `python industry.py invention <name> --sde <dir> [--skill N]`."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
TIMEOUT = 50

DECRYPTORS = [
    # name, probability multiplier %, runs, me, te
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
DECRYPTOR_ORDER = [d[0] for d in DECRYPTORS]
T2_HEADER = ["Decryptor", "Probability", "Runs", "ME", "TE"]
T3_HEADER = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]


def run_invention(name, skill=None):
    cmd = [sys.executable, str(ROOT / "industry.py"), "invention", name, "--sde", str(SDE)]
    if skill is not None:
        cmd += ["--skill", str(skill)]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), line
    return [c.strip() for c in s[1:-1].split("|")]


def parse_block(stdout, tech3):
    """Parse the canonical invention block, which must be the final lines of stdout."""
    lines = stdout.rstrip().splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM: ")]
    assert starts, "no ITEM: line in output:\n" + stdout
    block = lines[starts[-1]:]
    out = {}
    idx = 0
    for label in ["ITEM", "Group", "Market Group", "Tech Level"]:
        prefix = label + ": "
        assert block[idx].startswith(prefix), (idx, block[idx])
        out[label] = block[idx][len(prefix):].strip()
        idx += 1
    assert block[idx].strip() == "", block[idx]
    idx += 1
    assert block[idx].strip() == "Invention:", block[idx]
    idx += 1
    labels = ["Datacores", "Required Per Run", "Skills", "Time"]
    if not tech3:
        labels = ["Base"] + labels
    else:
        assert not block[idx].startswith("Base:"), "Tech III must not have a Base line"
    for label in labels:
        prefix = label + ": "
        assert block[idx].startswith(prefix), (idx, block[idx])
        out[label] = block[idx][len(prefix):].strip()
        idx += 1
    assert block[idx].strip() == "Probabilities:", block[idx]
    idx += 1
    header = cells(block[idx])
    assert header == (T3_HEADER if tech3 else T2_HEADER), block[idx]
    idx += 1
    sep = cells(block[idx])
    assert len(sep) == len(header), block[idx]
    for c in sep:
        assert c and set(c) <= set(":-") and "-" in c, block[idx]
    idx += 1
    rows = [cells(l) for l in block[idx:]]
    for r in rows:
        assert len(r) == len(header), r
        assert re.fullmatch(r"\d{1,3}\.\d\d", r[-4]), r
        for v in r[-3:]:
            assert re.fullmatch(r"-?\d+", v), r
    out["rows"] = rows
    return out


def invent(name, tech3, skill=None):
    proc = run_invention(name, skill)
    assert proc.returncode == 0, proc.stderr
    return parse_block(proc.stdout, tech3)


def expected_prob(base, skill, mult):
    p = base * (1 + 2 * skill / 30.0 + skill / 40.0) * (1 + mult / 100.0)
    return max(0.0, min(1.0, p)) * 100.0


def check_t2_rows(rows, base_prob, base_runs, skill):
    assert [r[0] for r in rows] == DECRYPTOR_ORDER
    for r, (name, mult, druns, dme, dte) in zip(rows, DECRYPTORS):
        assert float(r[1]) == pytest.approx(expected_prob(base_prob, skill, mult), abs=0.0051), r
        assert int(r[2]) == base_runs + druns, r
        assert int(r[3]) == 2 + dme, r
        assert int(r[4]) == 4 + dte, r


def expected_t3_rows(relics, skill):
    """relics: list of (name, base_chance, base_runs) in expected order."""
    rows = []
    for relic, base, runs in relics:
        for name, mult, druns, dme, dte in DECRYPTORS:
            rows.append((relic, name, expected_prob(base, skill, mult), runs + druns, 2 + dme, 4 + dte))
    return rows


def check_t3_rows(rows, relics, skill, ordered=True):
    exp = expected_t3_rows(relics, skill)
    got = rows if ordered else sorted(rows, key=lambda r: (r[0], r[1]))
    if not ordered:
        exp = sorted(exp, key=lambda r: (r[0], r[1]))
    assert len(got) == len(exp)
    for g, e in zip(got, exp):
        assert g[0] == e[0] and g[1] == e[1], (g, e)
        assert float(g[2]) == pytest.approx(e[2], abs=0.0051), (g, e)
        assert [int(g[3]), int(g[4]), int(g[5])] == list(e[3:]), (g, e)


# ---------------------------------------------------------------- spec examples

BARRAGE_HEAD = {
    "ITEM": "Barrage L (12775)",
    "Group": "Charge > Advanced Autocannon Ammo",
    "Market Group": "Ammunition & Charges > Projectile Ammo > Advanced Autocannon Ammo > Large",
    "Tech Level": "Tech II",
    "Base": "Nuclear L Blueprint (896)",
    "Datacores": "Datacore - Mechanical Engineering, Datacore - Nuclear Physics",
    "Required Per Run": "1",
    "Skills": "Mechanical Engineering, Minmatar Encryption Methods, Nuclear Physics",
    "Time": "1135",
}

BARRAGE_ROWS_5 = [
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

BARRAGE_ROWS_3 = [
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


def assert_head(b, head):
    for k, v in head.items():
        assert b[k] == v, (k, b[k], v)


def test_barrage_skill_5_spec_example():
    b = invent("Barrage L", tech3=False, skill=5)
    assert_head(b, BARRAGE_HEAD)
    assert b["rows"] == BARRAGE_ROWS_5


def test_barrage_skill_3_spec_example():
    b = invent("Barrage L", tech3=False, skill=3)
    assert_head(b, BARRAGE_HEAD)
    assert b["rows"] == BARRAGE_ROWS_3


def test_barrage_default_skill_is_5():
    b = invent("Barrage L", tech3=False)
    assert_head(b, BARRAGE_HEAD)
    assert b["rows"] == BARRAGE_ROWS_5


def test_barrage_by_blueprint_name():
    b = invent("Barrage L Blueprint", tech3=False, skill=5)
    assert_head(b, BARRAGE_HEAD)
    assert b["rows"] == BARRAGE_ROWS_5


def test_barrage_skill_1():
    b = invent("Barrage L", tech3=False, skill=1)
    assert_head(b, BARRAGE_HEAD)
    assert b["rows"][0] == ["None", "37.12", "10", "2", "4"]
    check_t2_rows(b["rows"], 0.34, 10, 1)


PROTEUS_HEAD = {
    "ITEM": "Proteus (29988)",
    "Group": "Ship > Strategic Cruiser",
    "Market Group": "Ships > Cruisers > Advanced Cruisers > Strategic Cruisers > Gallente",
    "Tech Level": "Tech III",
    "Datacores": "Datacore - Mechanical Engineering, Datacore - Plasma Physics",
    "Required Per Run": "3",
    "Skills": "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods",
    "Time": "60",
}

PROTEUS_ROWS_5 = [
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


def test_proteus_skill_5_spec_example():
    b = invent("Proteus", tech3=True, skill=5)
    assert_head(b, PROTEUS_HEAD)
    assert "Base" not in b
    assert b["rows"] == PROTEUS_ROWS_5


def test_proteus_by_blueprint_name_default_skill():
    b = invent("Proteus Blueprint", tech3=True)
    assert_head(b, PROTEUS_HEAD)
    assert b["rows"] == PROTEUS_ROWS_5


def test_proteus_skill_2():
    b = invent("Proteus", tech3=True, skill=2)
    assert_head(b, PROTEUS_HEAD)
    check_t3_rows(
        b["rows"],
        [("Intact Hull Section", 0.26, 20),
         ("Malfunctioning Hull Section", 0.21, 10),
         ("Wrecked Hull Section", 0.14, 3)],
        2,
    )


# ---------------------------------------------------------------- other items


def test_sabre_ship_tech_ii():
    b = invent("Sabre", tech3=False, skill=4)
    assert_head(b, {
        "ITEM": "Sabre (22456)",
        "Group": "Ship > Interdictor",
        "Market Group": "Ships > Destroyers > Advanced Destroyers > Interdictors > Minmatar",
        "Tech Level": "Tech II",
        "Base": "Thrasher Blueprint (16243)",
        "Datacores": "Datacore - High Energy Physics, Datacore - Minmatar Starship Engineering",
        "Required Per Run": "4",
        "Skills": "High Energy Physics, Minmatar Encryption Methods, Minmatar Starship Engineering",
        "Time": "1600",
    })
    check_t2_rows(b["rows"], 0.30, 1, 4)


def test_hammerhead_drone_tech_ii():
    b = invent("Hammerhead II Blueprint", tech3=False, skill=5)
    assert_head(b, {
        "ITEM": "Hammerhead II (2185)",
        "Group": "Drone > Combat Drone",
        "Market Group": "Drones > Combat Drones > Medium Scout Drones",
        "Tech Level": "Tech II",
        "Base": "Hammerhead I Blueprint (2184)",
        "Datacores": "Datacore - Electronic Engineering, Datacore - Graviton Physics",
        "Required Per Run": "2",
        "Skills": "Electronic Engineering, Gallente Encryption Methods, Graviton Physics",
        "Time": "265",
    })
    check_t2_rows(b["rows"], 0.34, 10, 5)


def test_time_rounded_up_entosis_link():
    # 68000 seconds -> 1133.33 minutes -> 1134
    b = invent("Entosis Link II", tech3=False, skill=5)
    assert_head(b, {
        "ITEM": "Entosis Link II (34595)",
        "Group": "Module > Entosis Link",
        "Market Group": "Ship Equipment > Scanning Equipment > Entosis Links",
        "Tech Level": "Tech II",
        "Base": "Entosis Link I Blueprint (34594)",
        "Datacores": "Datacore - Electronic Engineering, Datacore - Graviton Physics",
        "Required Per Run": "3",
        "Skills": "Electronic Engineering, Graviton Physics, Sleeper Encryption Methods",
        "Time": "1134",
    })
    check_t2_rows(b["rows"], 0.34, 10, 5)


def test_time_rounded_up_half_minute():
    # 766350 seconds -> 12772.5 minutes -> 12773
    b = invent("Large Industrial Core II", tech3=False, skill=3)
    assert b["ITEM"] == "Large Industrial Core II (58950)"
    assert b["Tech Level"] == "Tech II"
    assert b["Base"] == "Large Industrial Core I Blueprint (59171)"
    assert b["Datacores"] == "Datacore - Graviton Physics, Datacore - Quantum Physics"
    assert b["Required Per Run"] == "4"
    assert b["Skills"] == "Gallente Encryption Methods, Graviton Physics, Quantum Physics"
    assert b["Time"] == "12773"
    check_t2_rows(b["rows"], 0.34, 10, 3)


def test_tengu_subsystem_tech_iii():
    b = invent("Tengu Defensive - Covert Reconfiguration", tech3=True, skill=4)
    assert_head(b, {
        "ITEM": "Tengu Defensive - Covert Reconfiguration (45589)",
        "Group": "Subsystem > Defensive Subsystem",
        "Market Group": "Ship and Module Modifications > Subsystems > Caldari Subsystems > Caldari Defensive Subsystems",
        "Tech Level": "Tech III",
        "Datacores": "Datacore - Defensive Subsystems Engineering, Datacore - Hydromagnetic Physics",
        "Required Per Run": "3",
        "Skills": "Defensive Subsystem Technology, Hydromagnetic Physics, Sleeper Encryption Methods",
        "Time": "60",
    })
    check_t3_rows(
        b["rows"],
        [("Intact Armor Nanobot", 0.26, 20),
         ("Malfunctioning Armor Nanobot", 0.21, 10),
         ("Wrecked Armor Nanobot", 0.14, 3)],
        4,
    )


def test_hecate_tech_iii_destroyer_rows():
    b = invent("Hecate", tech3=True, skill=5)
    assert b["ITEM"] == "Hecate (35683)"
    assert b["Tech Level"] == "Tech III"
    assert b["Datacores"] == "Datacore - Mechanical Engineering, Datacore - Plasma Physics"
    assert b["Required Per Run"] == "3"
    assert b["Skills"] == "Mechanical Engineering, Plasma Physics, Sleeper Encryption Methods"
    assert b["Time"] == "60"
    check_t3_rows(
        b["rows"],
        [("Small Intact Hull Section", 0.26, 20),
         ("Small Malfunctioning Hull Section", 0.21, 10),
         ("Small Wrecked Hull Section", 0.14, 3)],
        5,
        ordered=False,
    )


def test_block_is_last_and_deterministic():
    a = run_invention("Proteus", 3)
    c = run_invention("Proteus", 3)
    assert a.returncode == 0 and c.returncode == 0
    assert a.stdout == c.stdout
    last = a.stdout.rstrip().splitlines()[-1]
    assert cells(last)[:2] == ["Wrecked Hull Section", "Symmetry Decryptor"]


def test_recipe_command_still_works():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), "recipe", "Barrage L", "--sde", str(SDE)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ITEM: Barrage L (12775)" in proc.stdout
    assert "Activity: Manufacturing" in proc.stdout
