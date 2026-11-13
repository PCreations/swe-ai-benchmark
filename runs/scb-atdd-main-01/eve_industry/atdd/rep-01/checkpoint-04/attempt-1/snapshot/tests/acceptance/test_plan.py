"""Acceptance tests for `python industry.py plan <build> --config <yaml> --sde <dir> --output <dir>`."""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
TIMEOUT = 50

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def run_plan(tmp_path, build, te_bonus=20, invention_skill=3):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "# build config\n"
        "te_bonus: %d\n"
        "invention_skill: %d\n" % (te_bonus, invention_skill)
    )
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), "plan", build,
         "--config", str(cfg), "--sde", str(SDE), "--output", str(out)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out


def read_rows(path, header):
    assert path.exists(), "missing %s" % path
    with open(path, newline="") as fh:
        rows = list(csv.reader(fh))
    rows = [r for r in rows if r]
    assert rows, "empty %s" % path
    assert [c.strip() for c in rows[0]] == header, rows[0]
    return [[c.strip() for c in r] for r in rows[1:]]


def materials(out):
    rows = read_rows(out / "materials.csv", MAT_HEADER)
    names = [r[0] for r in rows]
    assert names == sorted(names), names
    assert len(names) == len(set(names)), names
    return {r[0]: r[1:] for r in rows}


def jobs(out):
    return read_rows(out / "jobs.csv", JOB_HEADER)


def check_mat(mats, name, qty, volume):
    assert name in mats, (name, sorted(mats))
    to_buy, buy_volume, start, end = mats[name]
    assert int(to_buy) == qty, (name, to_buy)
    assert float(buy_volume) == pytest.approx(volume, abs=1e-6), (name, buy_volume)
    assert int(float(start)) == 0 and int(float(end)) == 0, (name, start, end)


# ---------------------------------------------------------------- spec examples

def test_example_barrage_invention_exact_files(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10")
    assert (out / "materials.csv").read_text().strip().splitlines() == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert (out / "jobs.csv").read_text().strip().splitlines() == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.28,10",
    ]


def test_example_barrage_manual_me_te_exact_files(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    assert (out / "materials.csv").read_text().strip().splitlines() == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert (out / "jobs.csv").read_text().strip().splitlines() == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.07,10",
    ]


# ---------------------------------------------------------------- item format

def test_item_format_assumes_me_te_zero(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 x10")
    mats = materials(out)
    assert set(mats) == {"Fernite Carbide", "Fullerides", "Morphite", "R.A.M.- Ammunition Tech"}
    check_mat(mats, "Fernite Carbide", 300000, 3000.0)
    check_mat(mats, "Fullerides", 120000, 18000.0)
    check_mat(mats, "Morphite", 1500, 15.0)
    check_mat(mats, "R.A.M.- Ammunition Tech", 100, 4.0)
    j = jobs(out)
    assert len(j) == 1
    assert j[0][0] == "Barrage L Blueprint"
    assert int(j[0][1]) == 10 and int(j[0][3]) == 10
    assert float(j[0][2]) == pytest.approx(1.33, abs=1e-9)


def test_item_format_defaults_count_to_one(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10")
    mats = materials(out)
    check_mat(mats, "Fernite Carbide", 30000, 300.0)
    check_mat(mats, "Morphite", 150, 1.5)
    check_mat(mats, "R.A.M.- Ammunition Tech", 10, 0.4)
    j = jobs(out)
    assert len(j) == 1
    assert int(j[0][1]) == 10 and int(j[0][3]) == 1


def test_item_format_defaults_runs_to_one(tmp_path):
    out = run_plan(tmp_path, "Barrage L")
    mats = materials(out)
    check_mat(mats, "Fernite Carbide", 3000, 30.0)
    check_mat(mats, "Fullerides", 1200, 180.0)
    check_mat(mats, "Morphite", 15, 0.15)
    check_mat(mats, "R.A.M.- Ammunition Tech", 1, 0.04)
    j = jobs(out)
    assert len(j) == 1
    assert j[0][0] == "Barrage L Blueprint"
    assert int(j[0][1]) == 1 and int(j[0][3]) == 1
    # 14400s * 0.8 = 11520s = 0.1333 days
    assert float(j[0][2]) == pytest.approx(0.13, abs=1e-9)


# ---------------------------------------------------------------- normal format

def test_normal_format_without_count(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20")
    mats = materials(out)
    check_mat(mats, "Fernite Carbide", 27000, 270.0)
    check_mat(mats, "Morphite", 135, 1.35)
    j = jobs(out)
    assert len(j) == 1
    assert int(j[0][1]) == 10 and int(j[0][3]) == 1
    assert float(j[0][2]) == pytest.approx(1.07, abs=1e-9)


def test_me_rounding_is_per_job(tmp_path):
    # 15 * 1 run * 0.9 = 13.5 -> 14 per job, x3 jobs = 42
    out = run_plan(tmp_path, "Barrage L 1 10 0 x3")
    mats = materials(out)
    check_mat(mats, "Morphite", 42, 0.42)
    check_mat(mats, "Fernite Carbide", 8100, 81.0)
    j = jobs(out)
    assert len(j) == 1
    assert int(j[0][1]) == 1 and int(j[0][3]) == 3


def test_te_bonus_from_config(tmp_path):
    # te_bonus 0: 14400s * 10 * 0.8 = 115200s = 1.33 days
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=0)
    j = jobs(out)
    assert len(j) == 1
    assert float(j[0][2]) == pytest.approx(1.33, abs=1e-9)
    # te_bonus 30: 14400 * 10 * 0.8 * 0.7 = 80640s = 0.93 days
    out2 = run_plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=30)
    j2 = jobs(out2)
    assert float(j2[0][2]) == pytest.approx(0.93, abs=1e-9)


# ---------------------------------------------------------------- invention

@pytest.mark.parametrize("skill,expected", [(1, 27), (3, 24), (5, 21)])
def test_invention_skill_from_config(tmp_path, skill, expected):
    out = run_plan(tmp_path, "Barrage L 10 None x10", invention_skill=skill)
    mats = materials(out)
    check_mat(mats, "Datacore - Mechanical Engineering", expected, expected * 0.1)
    check_mat(mats, "Datacore - Nuclear Physics", expected, expected * 0.1)
    check_mat(mats, "Morphite", 1470, 14.7)


def test_invention_with_decryptor(tmp_path):
    # Parity: ME 2+1=3, TE 4-2=2
    out = run_plan(tmp_path, "Barrage L 10 Parity Decryptor x10")
    mats = materials(out)
    check_mat(mats, "Morphite", 1460, 14.6)
    check_mat(mats, "Fernite Carbide", 291000, 2910.0)
    check_mat(mats, "Fullerides", 116400, 17460.0)
    check_mat(mats, "R.A.M.- Ammunition Tech", 100, 4.0)
    assert "Parity Decryptor" in mats
    dec = int(mats["Parity Decryptor"][0])
    assert dec > 0
    assert int(mats["Datacore - Mechanical Engineering"][0]) == dec
    assert int(mats["Datacore - Nuclear Physics"][0]) == dec
    j = jobs(out)
    assert len(j) == 1
    assert j[0][0] == "Barrage L Blueprint"
    assert int(j[0][1]) == 10 and int(j[0][3]) == 10
    # 14400 * 10 * 0.98 * 0.8 = 112896s = 1.31 days
    assert float(j[0][2]) == pytest.approx(1.31, abs=1e-9)


def test_invention_without_count(tmp_path):
    # 10 runs of a 10-run BPC -> 1 BPC -> ceil(1 / 0.4335) = 3 attempts
    out = run_plan(tmp_path, "Barrage L 10 None")
    mats = materials(out)
    check_mat(mats, "Datacore - Mechanical Engineering", 3, 0.3)
    check_mat(mats, "Morphite", 147, 1.47)
    j = jobs(out)
    assert len(j) == 1
    assert int(j[0][1]) == 10 and int(j[0][3]) == 1


# ---------------------------------------------------------------- reverse engineering

def test_reverse_engineering(tmp_path):
    # Intact Hull Section, no decryptor, skill 3: 20 runs, p = 33.15%, ME 2, TE 4.
    # 20 runs -> 1 BPC -> ceil(1 / 0.3315) = 4 attempts, 3 datacores each.
    out = run_plan(tmp_path, "Proteus 20 None Intact Hull Section x1")
    mats = materials(out)
    check_mat(mats, "Intact Hull Section", 4, 200.0)
    check_mat(mats, "Datacore - Mechanical Engineering", 12, 1.2)
    check_mat(mats, "Datacore - Plasma Physics", 12, 1.2)
    # 8 * 20 * 0.98 = 156.8 -> 157
    assert int(mats["Electromechanical Interface Nexus"][0]) == 157
    # 21 * 20 * 0.98 = 411.6 -> 412
    assert int(mats["Nanowire Composites"][0]) == 412
    j = jobs(out)
    assert len(j) == 1
    assert j[0][0] == "Proteus Blueprint"
    assert int(j[0][1]) == 20 and int(j[0][3]) == 1
    # 300000s * 20 * 0.96 * 0.8 = 4608000s = 53.33 days
    assert float(j[0][2]) == pytest.approx(53.33, abs=1e-9)


# ---------------------------------------------------------------- determinism

def test_plan_is_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = run_plan(tmp_path / "a", "Barrage L 10 None x10")
    b = run_plan(tmp_path / "b", "Barrage L 10 None x10")
    assert (a / "materials.csv").read_text() == (b / "materials.csv").read_text()
    assert (a / "jobs.csv").read_text() == (b / "jobs.csv").read_text()
