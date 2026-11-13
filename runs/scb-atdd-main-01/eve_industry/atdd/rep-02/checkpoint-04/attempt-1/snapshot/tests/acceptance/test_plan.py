"""Acceptance tests for the `plan` command.

    python industry.py plan <build string> --config <yaml> --sde <dir> --output <dir>

Writes ``materials.csv`` and ``jobs.csv`` into the output directory.
Most tests use the ``sde_invention`` fixture (a subset of the real SDE that
contains Barrage L, Proteus and a synthetic Test Blaster II).
"""
import csv
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
PROGRAM = os.path.join(ROOT, "industry.py")
FIXTURE_SDE = os.path.join(HERE, "sde_invention")
REAL_SDE = os.path.join(ROOT, "sde")
TIMEOUT = 50

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def write_config(tmp_path, te_bonus=20, invention_skill=3):
    path = tmp_path / "config.yaml"
    path.write_text(
        "# build config\n"
        f"te_bonus: {te_bonus}\n"
        f"invention_skill: {invention_skill}\n",
        encoding="utf-8",
    )
    return str(path)


def run_plan(tmp_path, build, sde=FIXTURE_SDE, te_bonus=20, invention_skill=3):
    config = write_config(tmp_path, te_bonus, invention_skill)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, PROGRAM, "plan", build, "--config", config,
           "--sde", sde, "--output", str(out)]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                       timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, f"exit {r.returncode}\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    return out


def read_lines(path):
    assert path.is_file(), f"missing output file {path}"
    lines = path.read_text(encoding="utf-8").splitlines()
    while lines and lines[-1].strip() == "":
        lines.pop()
    return lines


def read_rows(path, header):
    lines = read_lines(path)
    rows = list(csv.reader(lines))
    assert rows, f"{path} is empty"
    assert rows[0] == header, f"bad header in {path}: {rows[0]}"
    for r in rows[1:]:
        assert len(r) == len(header), f"bad row in {path}: {r}"
    return rows[1:]


def materials(out):
    rows = read_rows(out / "materials.csv", MAT_HEADER)
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), f"duplicated names: {names}"
    return {r[0]: r[1:] for r in rows}, names


def jobs(out):
    return read_rows(out / "jobs.csv", JOB_HEADER)


def check_materials(out, expected, exact_order=True, optional=()):
    """expected: list of (name, to_buy, buy_volume)."""
    got, names = materials(out)
    exp_names = [n for n, _, _ in expected]
    extra = set(names) - set(exp_names) - set(optional)
    missing = set(exp_names) - set(names)
    assert not missing and not extra, f"missing={missing} extra={extra} got={names}"
    if exact_order:
        assert names == exp_names, names
    for name, to_buy, volume in expected:
        row = got[name]
        assert int(row[0]) == to_buy, (name, row)
        assert float(row[1]) == pytest.approx(volume, rel=1e-9, abs=1e-6), (name, row)
        assert int(row[2]) == 0 and int(row[3]) == 0, (name, row)
    return got


def check_jobs(out, expected):
    """expected: list of (name, runs, days, count)."""
    rows = jobs(out)
    assert len(rows) == len(expected), rows
    for row, (name, runs, days, count) in zip(rows, expected):
        assert row[0] == name, rows
        assert int(row[1]) == runs, rows
        assert float(row[2]) == pytest.approx(days, abs=1e-9), rows
        assert int(row[3]) == count, rows


# ---------------------------------------------------------------- spec examples

INVENTION_MATERIALS = """\
name,to_buy,buy_volume,start_amount,end_amount
Datacore - Mechanical Engineering,24,2.4,0,0
Datacore - Nuclear Physics,24,2.4,0,0
Fernite Carbide,294000,2940.0,0,0
Fullerides,117600,17640.0,0,0
Morphite,1470,14.7,0,0
R.A.M.- Ammunition Tech,100,4.0,0,0""".splitlines()

INVENTION_JOBS = """\
name,runs,days,count
Barrage L Blueprint,10,1.28,10""".splitlines()

MANUAL_MATERIALS = """\
name,to_buy,buy_volume,start_amount,end_amount
Fernite Carbide,270000,2700.0,0,0
Fullerides,108000,16200.0,0,0
Morphite,1350,13.5,0,0
R.A.M.- Ammunition Tech,100,4.0,0,0""".splitlines()

MANUAL_JOBS = """\
name,runs,days,count
Barrage L Blueprint,10,1.07,10""".splitlines()

real_sde = pytest.mark.skipif(
    not os.path.isfile(os.path.join(REAL_SDE, "invTypes.csv.bz2")),
    reason="full SDE not available",
)


@pytest.mark.parametrize("sde", [FIXTURE_SDE, pytest.param(REAL_SDE, marks=real_sde)],
                         ids=["fixture", "real"])
def test_spec_example_invention(tmp_path, sde):
    out = run_plan(tmp_path, "Barrage L 10 None x10", sde=sde)
    assert read_lines(out / "materials.csv") == INVENTION_MATERIALS
    assert read_lines(out / "jobs.csv") == INVENTION_JOBS


@pytest.mark.parametrize("sde", [FIXTURE_SDE, pytest.param(REAL_SDE, marks=real_sde)],
                         ids=["fixture", "real"])
def test_spec_example_manual_me_te(tmp_path, sde):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", sde=sde)
    assert read_lines(out / "materials.csv") == MANUAL_MATERIALS
    assert read_lines(out / "jobs.csv") == MANUAL_JOBS


# ---------------------------------------------------------------- item format

def test_item_format_me_te_zero(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 x10")
    check_materials(out, [
        ("Fernite Carbide", 300000, 3000.0),
        ("Fullerides", 120000, 18000.0),
        ("Morphite", 1500, 15.0),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    # 14400 s * 0.8 * 10 runs = 115200 s = 1.333 days
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_item_format_defaults_to_one_run_one_job(tmp_path):
    out = run_plan(tmp_path, "Barrage L")
    check_materials(out, [
        ("Fernite Carbide", 3000, 30.0),
        ("Fullerides", 1200, 180.0),
        ("Morphite", 15, 0.15),
        ("R.A.M.- Ammunition Tech", 1, 0.04),
    ])
    check_jobs(out, [("Barrage L Blueprint", 1, 0.13, 1)])


def test_item_format_without_runs_but_with_jobs(tmp_path):
    out = run_plan(tmp_path, "Barrage L x3")
    check_materials(out, [
        ("Fernite Carbide", 9000, 90.0),
        ("Fullerides", 3600, 540.0),
        ("Morphite", 45, 0.45),
        ("R.A.M.- Ammunition Tech", 3, 0.12),
    ])
    check_jobs(out, [("Barrage L Blueprint", 1, 0.13, 3)])


def test_normal_format_without_job_count_is_one_job(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20")
    check_materials(out, [
        ("Fernite Carbide", 27000, 270.0),
        ("Fullerides", 10800, 1620.0),
        ("Morphite", 135, 1.35),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 1)])


# ---------------------------------------------------------------- config

def test_te_bonus_from_config(tmp_path):
    # 14400 s * (1 - 0) * (1 - 0.10) * 10 runs = 129600 s = 1.5 days
    out = run_plan(tmp_path, "Barrage L 10 x2", te_bonus=10)
    check_jobs(out, [("Barrage L Blueprint", 10, 1.5, 2)])


def test_te_bonus_zero_with_blueprint_te(tmp_path):
    # 14400 s * 0.8 * 1.0 * 10 runs = 115200 s = 1.33 days
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=0)
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_invention_skill_from_config(tmp_path):
    # skill 5: p = 0.34 * (1 + 5/30 + 5/30 + 5/40) = 0.4958; 10 BPCs -> 21 attempts
    out = run_plan(tmp_path, "Barrage L 10 None x10", invention_skill=5)
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 21, 2.1),
        ("Datacore - Nuclear Physics", 21, 2.1),
        ("Fernite Carbide", 294000, 2940.0),
        ("Fullerides", 117600, 17640.0),
        ("Morphite", 1470, 14.7),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.28, 10)])


# ---------------------------------------------------------------- invention

def test_invention_with_decryptor(tmp_path):
    # Accelerant: +20% probability, +1 run, ME 2+2=4, TE 4+10=14.
    # p = 0.4335 * 1.2 = 0.5202; 2 BPCs -> ceil(3.84) = 4 attempts.
    out = run_plan(tmp_path, "Barrage L 11 Accelerant Decryptor x2")
    check_materials(out, [
        ("Accelerant Decryptor", 4, 0.4),
        ("Datacore - Mechanical Engineering", 4, 0.4),
        ("Datacore - Nuclear Physics", 4, 0.4),
        ("Fernite Carbide", 63360, 633.6),
        ("Fullerides", 25344, 3801.6),
        ("Morphite", 318, 3.18),
        ("R.A.M.- Ammunition Tech", 22, 0.88),
    ])
    # 14400 * 0.86 * 0.8 * 11 = 108979.2 s = 1.26 days
    check_jobs(out, [("Barrage L Blueprint", 11, 1.26, 2)])


def test_invented_blueprint_reused_for_several_jobs(tmp_path):
    # Each invented BPC has 10 runs -> covers two 5-run jobs.
    # 10 jobs * 5 runs = 50 runs = 5 BPCs -> ceil(5 / 0.4335) = 12 attempts.
    out = run_plan(tmp_path, "Barrage L 5 None x10")
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 12, 1.2),
        ("Datacore - Nuclear Physics", 12, 1.2),
        ("Fernite Carbide", 147000, 1470.0),
        ("Fullerides", 58800, 8820.0),
        ("Morphite", 740, 7.4),
        ("R.A.M.- Ammunition Tech", 50, 2.0),
    ])
    # 14400 * 0.96 * 0.8 * 5 = 55296 s = 0.64 days
    check_jobs(out, [("Barrage L Blueprint", 5, 0.64, 10)])


def test_invention_probability_clamped_and_datacore_quantity(tmp_path):
    # Test Blaster II: p = min(1, 0.9 * 1.275) = 1; 1-run BPCs, 2 datacores each.
    out = run_plan(tmp_path, "Test Blaster II 1 None x3")
    check_materials(out, [
        ("Datacore - Alpha Studies", 6, 0.06),
        ("datacore - zeta Studies", 6, 0.06),
        ("Tritanium", 30, 0.3),
    ], exact_order=False)
    # 1200 * 0.96 * 0.8 = 921.6 s = 0.01 days
    check_jobs(out, [("Test Blaster II Blueprint", 1, 0.01, 3)])


# ---------------------------------------------------------------- reverse engineering

def test_reverse_engineering_from_relic(tmp_path):
    # Intact Hull Section: p = 0.26 * 1.275 = 0.3315, 20-run BPCs.
    # 1 BPC -> ceil(1 / 0.3315) = 4 attempts, 3 of each datacore per attempt.
    out = run_plan(tmp_path, "Proteus 1 None Intact Hull Section x1")
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 12, 1.2),
        ("Datacore - Plasma Physics", 12, 1.2),
        ("Electromechanical Interface Nexus", 8, 80.0),
        ("Emergent Neurovisual Interface", 2, 40.0),
        ("Fullerene Intercalated Sheets", 8, 40.0),
        ("Fulleroferrocene Power Conduits", 3, 15.0),
        ("Metallofullerene Plating", 16, 80.0),
        ("Nanowire Composites", 21, 105.0),
        ("Neurovisual Output Analyzer", 2, 10.0),
        ("R.A.M.- Starship Tech", 15, 0.6),
        ("Superconducting Magnetometric Amplifier", 12, 60.0),
    ], exact_order=False, optional=("Intact Hull Section",))
    got, _ = materials(out)
    if "Intact Hull Section" in got:
        assert int(got["Intact Hull Section"][0]) == 4
    # 300000 * 0.96 * 0.8 = 230400 s = 2.67 days
    check_jobs(out, [("Proteus Blueprint", 1, 2.67, 1)])


# ---------------------------------------------------------------- general

def test_materials_sorted_by_name_without_duplicates(tmp_path):
    out = run_plan(tmp_path, "Barrage L 11 Accelerant Decryptor x2")
    _, names = materials(out)
    assert names == sorted(names)


def test_output_is_deterministic_across_runs(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = run_plan(tmp_path / "a", "Barrage L 10 None x10")
    b = run_plan(tmp_path / "b", "Barrage L 10 None x10")
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()
