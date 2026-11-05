"""Acceptance tests for

`python industry.py plan <build string> --config <yaml> --sde <dir> --output <dir>`

which writes `materials.csv` and `jobs.csv` into the output directory.
Tests exercise the CLI only, against the SDE copy in tests/acceptance/sde.
"""
import csv
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def run_plan(tmp_path, build, te_bonus=20, invention_skill=3):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "te_bonus: %d\ninvention_skill: %d\n" % (te_bonus, invention_skill)
    )
    out = tmp_path / "out"
    out.mkdir()
    proc = subprocess.run(
        [sys.executable, ENTRY, "plan", build, "--config", str(cfg),
         "--sde", SDE, "--output", str(out)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, "exit %d\nstdout:\n%s\nstderr:\n%s" % (
        proc.returncode, proc.stdout, proc.stderr)
    return out


def read_csv(path):
    assert path.exists(), "%s was not created" % path
    with open(path, newline="") as fh:
        rows = [r for r in csv.reader(fh) if r]
    return rows[0], rows[1:]


def check_materials(out, expected):
    """expected: list of (name, to_buy, buy_volume) in required order."""
    header, rows = read_csv(out / "materials.csv")
    assert header == MAT_HEADER
    assert [r[0] for r in rows] == [e[0] for e in expected], rows
    for row, (name, to_buy, vol) in zip(rows, expected):
        assert len(row) == len(MAT_HEADER), row
        assert int(row[1]) == to_buy, (name, row)
        assert float(row[2]) == pytest.approx(vol, abs=1e-6), (name, row)
        assert float(row[3]) == 0, (name, row)
        assert float(row[4]) == 0, (name, row)


def check_jobs(out, expected):
    """expected: list of (name, runs, days, count) in required order."""
    header, rows = read_csv(out / "jobs.csv")
    assert header == JOB_HEADER
    assert len(rows) == len(expected), rows
    for row, (name, runs, days, count) in zip(rows, expected):
        assert len(row) == len(JOB_HEADER), row
        assert row[0] == name, row
        assert int(row[1]) == runs, row
        assert float(row[2]) == pytest.approx(days, abs=1e-9), row
        assert int(row[3]) == count, row


# ------------------------------------------------------- spec examples ------

def test_barrage_l_invention_example(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10")
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 24, 2.4),
        ("Datacore - Nuclear Physics", 24, 2.4),
        ("Fernite Carbide", 294000, 2940.0),
        ("Fullerides", 117600, 17640.0),
        ("Morphite", 1470, 14.7),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.28, 10)])


def test_barrage_l_invention_example_exact_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10")
    lines = (out / "materials.csv").read_text().splitlines()
    assert lines == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    jobs = (out / "jobs.csv").read_text().splitlines()
    assert jobs == ["name,runs,days,count", "Barrage L Blueprint,10,1.28,10"]


def test_barrage_l_manual_me_te_example(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    check_materials(out, [
        ("Fernite Carbide", 270000, 2700.0),
        ("Fullerides", 108000, 16200.0),
        ("Morphite", 1350, 13.5),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 10)])


def test_barrage_l_manual_me_te_example_exact_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    lines = (out / "materials.csv").read_text().splitlines()
    assert lines == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    jobs = (out / "jobs.csv").read_text().splitlines()
    assert jobs == ["name,runs,days,count", "Barrage L Blueprint,10,1.07,10"]


# ---------------------------------------------------------- item form -------

NAGA = ["Isogen", "Megacyte", "Mexallon", "Nocxium", "Pyerite",
        "Tritanium", "Zydrine"]
NAGA_BASE = [26000, 520, 234000, 10400, 1300000, 3640000, 2600]


def naga_materials(num, den=1):
    # all Naga materials are minerals with volume 0.01; results are integral
    return [(n, q * num // den, q * num / den * 0.01)
            for n, q in zip(NAGA, NAGA_BASE)]


def test_item_form_runs_and_jobs(tmp_path):
    out = run_plan(tmp_path, "Naga 2 x3")
    check_materials(out, naga_materials(6))
    # 250 min * 2 runs * 0.8 = 24000 s = 0.2777 days
    check_jobs(out, [("Naga Blueprint", 2, 0.28, 3)])


def test_item_form_defaults_to_one_run_one_job(tmp_path):
    out = run_plan(tmp_path, "Naga")
    check_materials(out, naga_materials(1))
    check_jobs(out, [("Naga Blueprint", 1, 0.14, 1)])


def test_item_form_missing_job_count_defaults_to_one(tmp_path):
    out = run_plan(tmp_path, "Naga 2")
    check_materials(out, naga_materials(2))
    check_jobs(out, [("Naga Blueprint", 2, 0.28, 1)])


def test_multi_word_item_form(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 x10")
    # ME 0
    check_materials(out, [
        ("Fernite Carbide", 300000, 3000.0),
        ("Fullerides", 120000, 18000.0),
        ("Morphite", 1500, 15.0),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    # 14400 s * 10 * 0.8 = 115200 s = 1.333 days
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_te_bonus_comes_from_config(tmp_path):
    out = run_plan(tmp_path, "Naga 2 x3", te_bonus=0)
    # 30000 s = 0.347 days
    check_jobs(out, [("Naga Blueprint", 2, 0.35, 3)])


# -------------------------------------------------------- normal form -------

def test_normal_form_me_te(tmp_path):
    out = run_plan(tmp_path, "Naga 1 10 20 x2")
    # ME 10 (x0.9) times 2 runs = x1.8
    check_materials(out, naga_materials(18, 10))
    # 15000 s * 0.8 * 0.8 = 9600 s = 0.111 days
    check_jobs(out, [("Naga Blueprint", 1, 0.11, 2)])


def test_normal_form_without_job_count(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20")
    check_materials(out, [
        ("Fernite Carbide", 27000, 270.0),
        ("Fullerides", 10800, 1620.0),
        ("Morphite", 135, 1.35),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 1)])


# ----------------------------------------------------- invention form -------

def test_invention_skill_comes_from_config(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", invention_skill=5)
    # p = 0.34 * (1 + 2*5/30 + 5/40) = 0.4958 -> ceil(10 / p) = 21 attempts
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 21, 2.1),
        ("Datacore - Nuclear Physics", 21, 2.1),
        ("Fernite Carbide", 294000, 2940.0),
        ("Fullerides", 117600, 17640.0),
        ("Morphite", 1470, 14.7),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.28, 10)])


def test_invention_with_decryptor(tmp_path):
    out = run_plan(tmp_path, "Barrage L 11 Accelerant Decryptor x1")
    # Accelerant: +20% chance, +1 run, ME 4, TE 14; p = 0.5202 -> 2 attempts
    check_materials(out, [
        ("Accelerant Decryptor", 2, 0.2),
        ("Datacore - Mechanical Engineering", 2, 0.2),
        ("Datacore - Nuclear Physics", 2, 0.2),
        ("Fernite Carbide", 31680, 316.8),
        ("Fullerides", 12672, 1900.8),
        ("Morphite", 159, 1.59),
        ("R.A.M.- Ammunition Tech", 11, 0.44),
    ])
    # 14400 * 11 * 0.86 * 0.8 = 108979.2 s = 1.261 days
    check_jobs(out, [("Barrage L Blueprint", 11, 1.26, 1)])


# ----------------------------------------------- reverse engineering --------

def test_reverse_engineering_proteus(tmp_path):
    out = run_plan(tmp_path, "Proteus 20 None Intact Hull Section x1")
    # Intact: base 0.26, 20 runs; skill 3 -> p = 0.3315 -> 4 attempts,
    # 3 of each datacore per attempt, one relic per attempt. ME 2, TE 4.
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 12, 1.2),
        ("Datacore - Plasma Physics", 12, 1.2),
        ("Electromechanical Interface Nexus", 157, 1570.0),
        ("Emergent Neurovisual Interface", 40, 800.0),
        ("Fullerene Intercalated Sheets", 157, 785.0),
        ("Fulleroferrocene Power Conduits", 59, 295.0),
        ("Intact Hull Section", 4, 200.0),
        ("Metallofullerene Plating", 314, 1570.0),
        ("Nanowire Composites", 412, 2060.0),
        ("Neurovisual Output Analyzer", 40, 200.0),
        ("R.A.M.- Starship Tech", 294, 11.76),
        ("Superconducting Magnetometric Amplifier", 236, 1180.0),
    ])
    # 300000 s * 20 * 0.96 * 0.8 = 4608000 s = 53.33 days
    check_jobs(out, [("Proteus Blueprint", 20, 53.33, 1)])


# ------------------------------------------------------------ general -------

def test_materials_have_unique_sorted_names(tmp_path):
    out = run_plan(tmp_path, "Proteus 20 None Intact Hull Section x1")
    _, rows = read_csv(out / "materials.csv")
    names = [r[0] for r in rows]
    assert names == sorted(names)
    assert len(names) == len(set(names))
