"""Acceptance tests for
`python industry.py plan <build string> --config <yaml> --sde <dir> --output <dir>`.

Uses only the public CLI. The SDE fixture lives in tests/acceptance/sde.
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


def run_plan(workdir, build, te_bonus=20, invention_skill=3):
    workdir.mkdir(parents=True, exist_ok=True)
    cfg = workdir / "config.yaml"
    cfg.write_text(f"te_bonus: {te_bonus}\ninvention_skill: {invention_skill}\n")
    out = workdir / "out"
    out.mkdir(exist_ok=True)
    res = subprocess.run(
        [sys.executable, ENTRY, "plan", build, "--config", str(cfg),
         "--sde", SDE, "--output", str(out)],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return out


def read(path, header):
    assert path.exists(), f"{path.name} not created"
    with open(path, newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.reader(fh) if r]
    assert rows[0] == header
    return rows[1:]


def check_materials(out, expected):
    """expected: list of (name, to_buy, buy_volume) in sorted order."""
    rows = read(out / "materials.csv", MAT_HEADER)
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), "duplicate material names"
    assert names == sorted(names)
    assert names == [e[0] for e in expected]
    for row, (name, to_buy, vol) in zip(rows, expected):
        assert int(row[1]) == to_buy, (name, row)
        assert float(row[2]) == pytest.approx(vol, abs=1e-6), (name, row)
        assert float(row[3]) == 0 and float(row[4]) == 0, (name, row)


def check_jobs(out, expected):
    """expected: list of (name, runs, days, count)."""
    rows = read(out / "jobs.csv", JOB_HEADER)
    assert len(rows) == len(expected), rows
    for row, (name, runs, days, count) in zip(rows, expected):
        assert row[0] == name
        assert int(row[1]) == runs, row
        assert float(row[2]) == pytest.approx(days, abs=1e-9), row
        assert int(row[3]) == count, row


# --- Spec examples ---------------------------------------------------------

def test_spec_invention_example(tmp_path):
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


def test_spec_invention_example_exact_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10")
    assert (out / "materials.csv").read_text().splitlines() == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert (out / "jobs.csv").read_text().splitlines() == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.28,10",
    ]


def test_spec_normal_example(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    check_materials(out, [
        ("Fernite Carbide", 270000, 2700.0),
        ("Fullerides", 108000, 16200.0),
        ("Morphite", 1350, 13.5),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 10)])


def test_spec_normal_example_exact_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    assert (out / "materials.csv").read_text().splitlines() == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert (out / "jobs.csv").read_text().splitlines() == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.07,10",
    ]


# --- Item format (ME/TE = 0) and defaults ---------------------------------

def test_item_format_me_te_zero(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 x10")
    check_materials(out, [
        ("Fernite Carbide", 300000, 3000.0),
        ("Fullerides", 120000, 18000.0),
        ("Morphite", 1500, 15.0),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    # 10 runs * 14400s * 0.8 = 115200s = 1.333 days
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_item_format_default_job_count(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10")
    check_materials(out, [
        ("Fernite Carbide", 30000, 300.0),
        ("Fullerides", 12000, 1800.0),
        ("Morphite", 150, 1.5),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 1)])


def test_item_format_default_runs_and_jobs(tmp_path):
    out = run_plan(tmp_path, "Barrage L")
    check_materials(out, [
        ("Fernite Carbide", 3000, 30.0),
        ("Fullerides", 1200, 180.0),
        ("Morphite", 15, 0.15),
        ("R.A.M.- Ammunition Tech", 1, 0.04),
    ])
    # 14400s * 0.8 = 11520s = 0.1333 days
    check_jobs(out, [("Barrage L Blueprint", 1, 0.13, 1)])


def test_normal_default_job_count(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20")
    check_materials(out, [
        ("Fernite Carbide", 27000, 270.0),
        ("Fullerides", 10800, 1620.0),
        ("Morphite", 135, 1.35),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 1)])


# --- Config te_bonus -------------------------------------------------------

def test_te_bonus_zero(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=0)
    # 10 * 14400 * 0.8 = 115200s = 1.333 days
    check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])
    check_materials(out, [
        ("Fernite Carbide", 270000, 2700.0),
        ("Fullerides", 108000, 16200.0),
        ("Morphite", 1350, 13.5),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])


def test_te_bonus_thirty(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=30)
    # 10 * 14400 * 0.8 * 0.7 = 80640s = 0.9333 days
    check_jobs(out, [("Barrage L Blueprint", 10, 0.93, 10)])


# --- Invention with a decryptor / config skill ----------------------------

def test_invention_with_decryptor(tmp_path):
    # Attainment: prob 78.03% (skill 3), runs 14, ME 1, TE 8.
    # 2 jobs x 14 runs -> 2 blueprints -> ceil(2 / 0.7803) = 3 attempts.
    out = run_plan(tmp_path, "Barrage L 14 Attainment Decryptor x2")
    check_materials(out, [
        ("Attainment Decryptor", 3, 0.3),
        ("Datacore - Mechanical Engineering", 3, 0.3),
        ("Datacore - Nuclear Physics", 3, 0.3),
        ("Fernite Carbide", 83160, 831.6),
        ("Fullerides", 33264, 4989.6),
        ("Morphite", 416, 4.16),
        ("R.A.M.- Ammunition Tech", 28, 1.12),
    ])
    # 14 * 14400 * 0.92 * 0.8 = 148377.6s = 1.717 days
    check_jobs(out, [("Barrage L Blueprint", 14, 1.72, 2)])


def test_invention_single_job_default_count(tmp_path):
    # 1 blueprint -> ceil(1 / 0.4335) = 3 attempts
    out = run_plan(tmp_path, "Barrage L 10 None")
    check_materials(out, [
        ("Datacore - Mechanical Engineering", 3, 0.3),
        ("Datacore - Nuclear Physics", 3, 0.3),
        ("Fernite Carbide", 29400, 294.0),
        ("Fullerides", 11760, 1764.0),
        ("Morphite", 147, 1.47),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    check_jobs(out, [("Barrage L Blueprint", 10, 1.28, 1)])


def test_invention_skill_from_config(tmp_path):
    # Higher invention skill -> higher probability -> fewer datacores.
    def datacores(out):
        rows = read(out / "materials.csv", MAT_HEADER)
        return {r[0]: int(r[1]) for r in rows}["Datacore - Nuclear Physics"]

    low = run_plan(tmp_path / "low", "Barrage L 10 None x10", invention_skill=1)
    high = run_plan(tmp_path / "high", "Barrage L 10 None x10", invention_skill=5)
    assert datacores(low) > 24 > datacores(high)
