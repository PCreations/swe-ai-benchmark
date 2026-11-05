"""Acceptance tests for
`python industry.py plan <build string> --config <yaml> --sde <dir> --output <dir>`.

Only the public CLI is used. The SDE fixture lives in tests/acceptance/sde.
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

MAT_HEADER = "name,to_buy,buy_volume,start_amount,end_amount"
JOB_HEADER = "name,runs,days,count"


def plan(tmp_path, build, te_bonus=20, invention_skill=3):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"te_bonus: {te_bonus}\ninvention_skill: {invention_skill}\n")
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    res = subprocess.run(
        [sys.executable, ENTRY, "plan", build, "--config", str(cfg),
         "--sde", SDE, "--output", str(out)],
        capture_output=True, text=True, cwd=ROOT, timeout=300,
    )
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return out


def read_text(path):
    assert path.exists(), f"missing {path}"
    return path.read_text().replace("\r\n", "\n").strip("\n")


def read_rows(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def materials(out):
    text = read_text(out / "materials.csv")
    assert text.split("\n")[0] == MAT_HEADER
    rows = read_rows(out / "materials.csv")
    names = [r["name"] for r in rows]
    assert names == sorted(names), names
    assert len(names) == len(set(names)), names
    return {
        r["name"]: (int(r["to_buy"]), float(r["buy_volume"]),
                    int(r["start_amount"]), int(r["end_amount"]))
        for r in rows
    }


def jobs(out):
    text = read_text(out / "jobs.csv")
    assert text.split("\n")[0] == JOB_HEADER
    return [(r["name"], int(r["runs"]), float(r["days"]), int(r["count"]))
            for r in read_rows(out / "jobs.csv")]


def assert_materials(actual, expected):
    """expected: {name: (to_buy, buy_volume)}; start/end amounts must be 0."""
    assert sorted(actual) == sorted(expected), (sorted(actual), sorted(expected))
    for name, (qty, vol) in expected.items():
        a_qty, a_vol, start, end = actual[name]
        assert a_qty == qty, (name, a_qty, qty)
        assert a_vol == pytest.approx(vol, abs=1e-6), (name, a_vol, vol)
        assert (start, end) == (0, 0), name


def assert_jobs(actual, expected):
    assert len(actual) == len(expected), (actual, expected)
    for a, e in zip(actual, expected):
        assert a[0] == e[0] and a[1] == e[1] and a[3] == e[3], (a, e)
        assert a[2] == pytest.approx(e[2], abs=0.0051), (a, e)


# ------------------------------------------------------------ spec examples

def test_spec_example_barrage_invention(tmp_path):
    out = plan(tmp_path, "Barrage L 10 None x10")
    assert read_text(out / "materials.csv") == "\n".join([
        MAT_HEADER,
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ])
    assert read_text(out / "jobs.csv") == "\n".join([
        JOB_HEADER,
        "Barrage L Blueprint,10,1.28,10",
    ])


def test_spec_example_barrage_manual_me_te(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20 x10")
    assert read_text(out / "materials.csv") == "\n".join([
        MAT_HEADER,
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ])
    assert read_text(out / "jobs.csv") == "\n".join([
        JOB_HEADER,
        "Barrage L Blueprint,10,1.07,10",
    ])


# ------------------------------------------------------------ item format

def test_item_format_assumes_me_te_zero(tmp_path):
    out = plan(tmp_path, "Barrage L 10 x10")
    assert_materials(materials(out), {
        "Fernite Carbide": (300000, 3000.0),
        "Fullerides": (120000, 18000.0),
        "Morphite": (1500, 15.0),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })
    # 14400s * 10 runs * (1 - 0.20) = 115200s = 1.333 days
    assert_jobs(jobs(out), [("Barrage L Blueprint", 10, 1.33, 10)])


def test_item_format_name_only_is_one_run_one_job(tmp_path):
    out = plan(tmp_path, "Barrage L")
    assert_materials(materials(out), {
        "Fernite Carbide": (3000, 30.0),
        "Fullerides": (1200, 180.0),
        "Morphite": (15, 0.15),
        "R.A.M.- Ammunition Tech": (1, 0.04),
    })
    # 14400s * 0.8 = 11520s = 0.1333 days
    assert_jobs(jobs(out), [("Barrage L Blueprint", 1, 0.13, 1)])


def test_missing_job_count_defaults_to_one(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20")
    assert_materials(materials(out), {
        "Fernite Carbide": (27000, 270.0),
        "Fullerides": (10800, 1620.0),
        "Morphite": (135, 1.35),
        "R.A.M.- Ammunition Tech": (10, 0.4),
    })
    assert_jobs(jobs(out), [("Barrage L Blueprint", 10, 1.07, 1)])


# ------------------------------------------------------------ config

def test_te_bonus_comes_from_config(tmp_path):
    out = plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=0)
    # 14400s * 10 * 0.8 * 1.0 = 1.333 days
    assert_jobs(jobs(out), [("Barrage L Blueprint", 10, 1.33, 10)])
    out = plan(tmp_path, "Barrage L 10 10 20 x10", te_bonus=30)
    # 14400s * 10 * 0.8 * 0.7 = 0.933 days
    assert_jobs(jobs(out), [("Barrage L Blueprint", 10, 0.93, 10)])


def test_invention_skill_comes_from_config(tmp_path):
    out = plan(tmp_path, "Barrage L 10 None x10", invention_skill=5)
    # p = 49.58%, 10 blueprints of 10 runs -> ceil(10 / 0.4958) = 21 attempts
    assert_materials(materials(out), {
        "Datacore - Mechanical Engineering": (21, 2.1),
        "Datacore - Nuclear Physics": (21, 2.1),
        "Fernite Carbide": (294000, 2940.0),
        "Fullerides": (117600, 17640.0),
        "Morphite": (1470, 14.7),
        "R.A.M.- Ammunition Tech": (100, 4.0),
    })
    assert_jobs(jobs(out), [("Barrage L Blueprint", 10, 1.28, 10)])


# ------------------------------------------------------------ invention / RE

def test_invention_with_decryptor(tmp_path):
    out = plan(tmp_path, "Barrage L 14 Attainment Decryptor x4")
    # Skill 3 + Attainment: p = 78.03%, runs 14, ME 1, TE 8.
    # 56 runs -> 4 blueprints -> ceil(4 / 0.7803) = 6 attempts.
    assert_materials(materials(out), {
        "Attainment Decryptor": (6, 0.6),
        "Datacore - Mechanical Engineering": (6, 0.6),
        "Datacore - Nuclear Physics": (6, 0.6),
        "Fernite Carbide": (166320, 1663.2),
        "Fullerides": (66528, 9979.2),
        "Morphite": (832, 8.32),
        "R.A.M.- Ammunition Tech": (56, 2.24),
    })
    # 14400 * 14 * 0.92 * 0.8 = 148377.6s = 1.717 days
    assert_jobs(jobs(out), [("Barrage L Blueprint", 14, 1.72, 4)])


def test_reverse_engineering(tmp_path):
    out = plan(tmp_path, "Proteus 20 None Intact Hull Section x1")
    # Skill 3, Intact Hull Section, no decryptor: p = 33.15%, runs 20, ME 2, TE 4.
    # 1 blueprint -> ceil(1 / 0.3315) = 4 attempts, 3 of each datacore each.
    assert_materials(materials(out), {
        "Datacore - Mechanical Engineering": (12, 1.2),
        "Datacore - Plasma Physics": (12, 1.2),
        "Electromechanical Interface Nexus": (157, 1570.0),
        "Emergent Neurovisual Interface": (40, 800.0),
        "Fullerene Intercalated Sheets": (157, 785.0),
        "Fulleroferrocene Power Conduits": (59, 295.0),
        "Intact Hull Section": (4, 200.0),
        "Metallofullerene Plating": (314, 1570.0),
        "Nanowire Composites": (412, 2060.0),
        "Neurovisual Output Analyzer": (40, 200.0),
        "R.A.M.- Starship Tech": (294, 11.76),
        "Superconducting Magnetometric Amplifier": (236, 1180.0),
    })
    # 300000s * 20 * 0.96 * 0.8 = 4608000s = 53.33 days
    assert_jobs(jobs(out), [("Proteus Blueprint", 20, 53.33, 1)])
