"""Acceptance tests for `python industry.py plan <build> --config <yaml> --sde <dir> --output <dir>`."""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SDE = Path(__file__).resolve().parent / "sde"
TIMEOUT = 50

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def run(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def plan(tmp_path, build, te_bonus=20, invention_skill=3):
    config = tmp_path / "config.yaml"
    config.write_text(
        "# build config\n"
        f"te_bonus: {te_bonus} # skill TE bonus\n"
        f"invention_skill: {invention_skill}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    proc = run("plan", build, "--config", str(config), "--sde", str(SDE), "--output", str(out))
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert (out / "materials.csv").is_file(), "materials.csv not created"
    assert (out / "jobs.csv").is_file(), "jobs.csv not created"
    return out


def read_rows(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return [r for r in csv.reader(fh) if r]


def read_text_lines(path):
    return [l.rstrip("\r") for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def materials(out):
    rows = read_rows(out / "materials.csv")
    assert rows[0] == MAT_HEADER
    return rows[1:]


def jobs(out):
    rows = read_rows(out / "jobs.csv")
    assert rows[0] == JOB_HEADER
    return rows[1:]


def mat_map(rows):
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), f"duplicate names: {names}"
    assert names == sorted(names), f"not sorted by name: {names}"
    return {r[0]: (int(r[1]), float(r[2]), int(r[3]), int(r[4])) for r in rows}


def assert_materials(out, expected):
    """expected: {name: (to_buy, buy_volume)}; start/end amounts expected 0."""
    got = mat_map(materials(out))
    assert set(got) == set(expected), f"got {sorted(got)}, expected {sorted(expected)}"
    for name, (to_buy, volume) in expected.items():
        g = got[name]
        assert g[0] == to_buy, (name, g)
        assert g[1] == pytest.approx(volume, abs=1e-6), (name, g)
        assert g[2] == 0 and g[3] == 0, (name, g)


def assert_jobs(out, expected):
    """expected: list of (name, runs, days, count)."""
    got = jobs(out)
    assert len(got) == len(expected), got
    for g, e in zip(got, expected):
        assert g[0] == e[0], got
        assert int(g[1]) == e[1], got
        assert float(g[2]) == pytest.approx(e[2], abs=1e-9), got
        assert int(g[3]) == e[3], got


# --------------------------------------------------------------------------
# Spec examples: exact file contents
# --------------------------------------------------------------------------

def test_example_invention_exact(tmp_path):
    out = plan(tmp_path, "Barrage L 10 None x10")
    assert read_text_lines(out / "materials.csv") == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert read_text_lines(out / "jobs.csv") == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.28,10",
    ]


def test_example_normal_me_te_exact(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20 x10")
    assert read_text_lines(out / "materials.csv") == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert read_text_lines(out / "jobs.csv") == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.07,10",
    ]


# --------------------------------------------------------------------------
# Item form (ME/TE = 0) and defaults
# --------------------------------------------------------------------------

def test_item_form_me_te_zero(tmp_path):
    out = plan(tmp_path, "Barrage L 10 x10")
    assert_materials(out, {
        "Fernite Carbide": (300000, 3000.0),
        "Fullerides": (120000, 18000.0),
        "Morphite": (1500, 15.0),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })
    # 240 min * 10 runs * (1 - 0.20) = 115200 s = 1.333 days
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_item_form_without_job_count_defaults_to_one(tmp_path):
    out = plan(tmp_path, "Barrage L 10")
    assert_materials(out, {
        "Fernite Carbide": (30000, 300.0),
        "Fullerides": (12000, 1800.0),
        "Morphite": (150, 1.5),
        "R.A.M.- Ammunition Tech": (10, 0.4),
    })
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.33, 1)])


def test_item_name_only_defaults_to_one_run_one_job(tmp_path):
    out = plan(tmp_path, "Barrage L")
    assert_materials(out, {
        "Fernite Carbide": (3000, 30.0),
        "Fullerides": (1200, 180.0),
        "Morphite": (15, 0.15),
        "R.A.M.- Ammunition Tech": (1, 0.04),
    })
    # 14400 s * 0.8 = 11520 s = 0.1333 days
    assert_jobs(out, [("Barrage L Blueprint", 1, 0.13, 1)])


def test_normal_form_without_job_count_defaults_to_one(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20")
    assert_materials(out, {
        "Fernite Carbide": (27000, 270.0),
        "Fullerides": (10800, 1620.0),
        "Morphite": (135, 1.35),
        "R.A.M.- Ammunition Tech": (10, 0.4),
    })
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.07, 1)])


# --------------------------------------------------------------------------
# Config effects
# --------------------------------------------------------------------------

def test_te_bonus_from_config(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=0)
    # 14400 s * 10 * 0.8 = 115200 s = 1.33 days
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])
    assert_materials(out, {
        "Fernite Carbide": (270000, 2700.0),
        "Fullerides": (108000, 16200.0),
        "Morphite": (1350, 13.5),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })


def test_invention_skill_from_config(tmp_path):
    # skill 5 -> 49.58% chance; 10 blueprints / 0.4958 = 20.17 -> 21 attempts
    out = plan(tmp_path, "Barrage L 10 None x10", invention_skill=5)
    assert_materials(out, {
        "Datacore - Mechanical Engineering": (21, 2.1),
        "Datacore - Nuclear Physics": (21, 2.1),
        "Fernite Carbide": (294000, 2940.0),
        "Fullerides": (117600, 17640.0),
        "Morphite": (1470, 14.7),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.28, 10)])


# --------------------------------------------------------------------------
# Invention variations
# --------------------------------------------------------------------------

def test_invention_with_decryptor(tmp_path):
    # Process Decryptor: 47.69% chance, +0 runs, ME 2+3=5, TE 4+6=10
    # attempts = ceil(10 / 0.4769) = 21, one decryptor consumed per attempt
    out = plan(tmp_path, "Barrage L 10 Process Decryptor x10")
    assert_materials(out, {
        "Datacore - Mechanical Engineering": (21, 2.1),
        "Datacore - Nuclear Physics": (21, 2.1),
        "Fernite Carbide": (285000, 2850.0),
        "Fullerides": (114000, 17100.0),
        "Morphite": (1430, 14.3),
        "Process Decryptor": (21, 2.1),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })
    # 14400 * 10 * 0.9 * 0.8 = 103680 s = 1.2 days
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.2, 10)])


def test_invention_partial_runs_reuse_blueprint(tmp_path):
    # 10 jobs x 5 runs = 50 runs; invented BPC has 10 runs -> 5 BPCs needed
    # attempts = ceil(5 / 0.4335) = 12
    out = plan(tmp_path, "Barrage L 5 None x10")
    assert_materials(out, {
        "Datacore - Mechanical Engineering": (12, 1.2),
        "Datacore - Nuclear Physics": (12, 1.2),
        "Fernite Carbide": (147000, 1470.0),
        "Fullerides": (58800, 8820.0),
        "Morphite": (740, 7.4),
        "R.A.M.- Ammunition Tech": (50, 2.0),
    })
    # 14400 * 5 * 0.96 * 0.8 = 55296 s = 0.64 days
    assert_jobs(out, [("Barrage L Blueprint", 5, 0.64, 10)])


def test_invention_without_job_count_defaults_to_one(tmp_path):
    # 1 BPC needed: ceil(1 / 0.4335) = 3 attempts
    out = plan(tmp_path, "Barrage L 10 None")
    assert_materials(out, {
        "Datacore - Mechanical Engineering": (3, 0.3),
        "Datacore - Nuclear Physics": (3, 0.3),
        "Fernite Carbide": (29400, 294.0),
        "Fullerides": (11760, 1764.0),
        "Morphite": (147, 1.47),
        "R.A.M.- Ammunition Tech": (10, 0.4),
    })
    assert_jobs(out, [("Barrage L Blueprint", 10, 1.28, 1)])


# --------------------------------------------------------------------------
# Output structure
# --------------------------------------------------------------------------

def test_output_files_headers(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20 x10")
    assert read_text_lines(out / "materials.csv")[0] == ",".join(MAT_HEADER)
    assert read_text_lines(out / "jobs.csv")[0] == ",".join(JOB_HEADER)


def test_plan_is_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = plan(tmp_path / "a", "Barrage L 10 None x10")
    b = plan(tmp_path / "b", "Barrage L 10 None x10")
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_text(encoding="utf-8") == (b / name).read_text(encoding="utf-8")
