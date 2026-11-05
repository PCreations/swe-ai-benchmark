"""Acceptance tests for
`python industry.py invention <name> --sde <dir> [--skill <1-5>]`.

Tests exercise the CLI only, against the SDE copy in tests/acceptance/sde.
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")


def run(*args):
    return subprocess.run(
        [sys.executable, ENTRY, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


def run_invention(name, skill=None):
    args = ["invention", name, "--sde", SDE]
    if skill is not None:
        args += ["--skill", str(skill)]
    return run(*args)


def tail_block(stdout, expected):
    """Return the last len(expected) lines of stdout (trailing whitespace on
    the whole output ignored)."""
    lines = stdout.rstrip("\n").splitlines()
    return lines[-len(expected):]


def assert_ends_with(result, expected_text):
    assert result.returncode == 0, result.stderr
    expected = expected_text.strip("\n").splitlines()
    got = tail_block(result.stdout, expected)
    assert [l.rstrip() for l in got] == [l.rstrip() for l in expected], (
        "output:\n" + result.stdout
    )


T2_HEADER = (
    "| Decryptor                       | Probability | Runs | ME | TE |\n"
    "|---------------------------------|-------------|------|----|----|\n"
)
T3_HEADER = (
    "| Invented From                | Decryptor                       "
    "| Probability | Runs | ME | TE |\n"
    "|------------------------------|---------------------------------"
    "|-------------|------|----|----|\n"
)


def t2_row(dec, p, r, me, te):
    return f"| {dec:<32}| {p:<12}| {r:<5}| {me:<3}| {te:<3}|"


def t3_row(rel, dec, p, r, me, te):
    return f"| {rel:<29}" + t2_row(dec, p, r, me, te)


BARRAGE_L_SKILL5 = """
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

BARRAGE_L_SKILL3 = """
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

PROTEUS_TABLE = """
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

PROTEUS_SKILL5 = """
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
""" + PROTEUS_TABLE.lstrip("\n")


# ---------------------------------------------------------------- spec examples

def test_barrage_l_skill5_example():
    assert_ends_with(run_invention("Barrage L", 5), BARRAGE_L_SKILL5)


def test_barrage_l_skill3_example():
    assert_ends_with(run_invention("Barrage L", 3), BARRAGE_L_SKILL3)


def test_proteus_skill5_example():
    assert_ends_with(run_invention("Proteus", 5), PROTEUS_SKILL5)


# ---------------------------------------------------------------- defaults / resolution

def test_default_skill_is_5():
    assert_ends_with(run_invention("Barrage L"), BARRAGE_L_SKILL5)


def test_tech2_blueprint_name_resolves_to_product():
    assert_ends_with(run_invention("Barrage L Blueprint", 5), BARRAGE_L_SKILL5)


def test_tech3_blueprint_name_resolves_to_product():
    assert_ends_with(run_invention("Proteus Blueprint"), PROTEUS_SKILL5)


def test_free_form_output_allowed_but_block_is_last():
    r = run_invention("Barrage L", 5)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.rstrip("\n").splitlines()
    assert lines[-1].startswith("| Symmetry Decryptor")
    item_idx = max(i for i, l in enumerate(lines) if l.startswith("ITEM: "))
    assert len(lines) - item_idx == len(BARRAGE_L_SKILL5.strip("\n").splitlines())


# ---------------------------------------------------------------- other items

def test_ishtar_skill4_tech2_ship():
    rows = [
        ("None", "35.53", 1, 2, 4),
        ("Accelerant Decryptor", "42.64", 2, 4, 14),
        ("Attainment Decryptor", "63.96", 5, 1, 8),
        ("Augmentation Decryptor", "21.32", 10, 0, 6),
        ("Optimized Attainment Decryptor", "67.51", 3, 3, 2),
        ("Optimized Augmentation Decryptor", "31.98", 8, 4, 4),
        ("Parity Decryptor", "53.30", 4, 3, 2),
        ("Process Decryptor", "39.09", 1, 5, 10),
        ("Symmetry Decryptor", "35.53", 3, 3, 12),
    ]
    expected = (
        "ITEM: Ishtar (12005)\n"
        "Group: Ship > Heavy Assault Cruiser\n"
        "Market Group: Ships > Cruisers > Advanced Cruisers > "
        "Heavy Assault Cruisers > Gallente\n"
        "Tech Level: Tech II\n"
        "\n"
        "Invention:\n"
        "Base: Vexor Blueprint (971)\n"
        "Datacores: Datacore - Gallentean Starship Engineering, "
        "Datacore - Mechanical Engineering\n"
        "Required Per Run: 8\n"
        "Skills: Gallente Encryption Methods, Gallente Starship Engineering, "
        "Mechanical Engineering\n"
        "Time: 2135\n"
        "Probabilities:\n" + T2_HEADER + "\n".join(t2_row(*r) for r in rows)
    )
    assert_ends_with(run_invention("Ishtar", 4), expected)


def test_legion_tech3_skill5():
    expected = (
        "ITEM: Legion (29986)\n"
        "Group: Ship > Strategic Cruiser\n"
        "Market Group: Ships > Cruisers > Advanced Cruisers > "
        "Strategic Cruisers > Amarr\n"
        "Tech Level: Tech III\n"
        "\n"
        "Invention:\n"
        "Datacores: Datacore - Mechanical Engineering, Datacore - Plasma Physics\n"
        "Required Per Run: 3\n"
        "Skills: Mechanical Engineering, Plasma Physics, "
        "Sleeper Encryption Methods\n"
        "Time: 60\n"
        "Probabilities:\n" + PROTEUS_TABLE.lstrip("\n")
    )
    assert_ends_with(run_invention("Legion", 5), expected)


def test_header_lines_match_recipe_command():
    inv = run_invention("Ishtar", 5)
    rec = run("recipe", "Ishtar", "--sde", SDE)
    assert inv.returncode == 0, inv.stderr
    assert rec.returncode == 0, rec.stderr

    def header(out):
        lines = out.splitlines()
        i = max(k for k, l in enumerate(lines) if l.startswith("ITEM: "))
        return lines[i:i + 3]

    assert header(inv.stdout) == header(rec.stdout)


def test_tech3_has_no_base_line_and_tech2_has_one():
    t3 = run_invention("Proteus")
    t2 = run_invention("Barrage L")
    assert t3.returncode == 0 and t2.returncode == 0
    assert not any(l.startswith("Base: ") for l in t3.stdout.splitlines()[-40:])
    assert "Base: Nuclear L Blueprint (896)" in t2.stdout.splitlines()


@pytest.mark.parametrize("skill", [1, 2, 3, 4, 5])
def test_none_row_probability_follows_formula_for_each_skill(skill):
    # Barrage L: base 0.34, two science skills + one encryption skill.
    p = 0.34 * (1 + 2 * skill / 30 + skill / 40) * 100
    r = run_invention("Barrage L", skill)
    assert r.returncode == 0, r.stderr
    none_rows = [l for l in r.stdout.splitlines() if l.startswith("| None ")]
    assert none_rows, r.stdout
    cells = [c.strip() for c in none_rows[-1].strip("|").split("|")]
    assert cells[0] == "None"
    assert abs(float(cells[1]) - p) <= 0.006
    assert cells[2:] == ["10", "2", "4"]
