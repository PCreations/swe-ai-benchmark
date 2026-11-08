"""Acceptance tests for the `plan` command (build plan -> materials.csv / jobs.csv)."""
import csv
import io

import pytest

from conftest import SDE_DIR, run_cli

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def plan(tmp_path, build, te_bonus=20, invention_skill=3, tag="out"):
    cfg = tmp_path / f"{tag}_config.yaml"
    cfg.write_text(
        "# build config\n"
        f"te_bonus: {te_bonus}\n"
        f"invention_skill: {invention_skill}\n",
        encoding="utf-8",
    )
    out = tmp_path / tag
    out.mkdir()
    proc = run_cli("plan", build, "--config", str(cfg), "--sde", str(SDE_DIR),
                   "--output", str(out))
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    mats = (out / "materials.csv").read_text(encoding="utf-8")
    jobs = (out / "jobs.csv").read_text(encoding="utf-8")
    return mats, jobs


def lines(text):
    return [l.rstrip("\r") for l in text.strip().splitlines()]


def rows(text):
    return list(csv.reader(io.StringIO(text.strip())))


def as_dict(text):
    r = rows(text)
    return {row[0]: row[1:] for row in r[1:]}


# ---------------------------------------------------------------------------
# Spec examples, verbatim
# ---------------------------------------------------------------------------

BARRAGE_INV_MATS = """\
name,to_buy,buy_volume,start_amount,end_amount
Datacore - Mechanical Engineering,24,2.4,0,0
Datacore - Nuclear Physics,24,2.4,0,0
Fernite Carbide,294000,2940.0,0,0
Fullerides,117600,17640.0,0,0
Morphite,1470,14.7,0,0
R.A.M.- Ammunition Tech,100,4.0,0,0
"""
BARRAGE_INV_JOBS = """\
name,runs,days,count
Barrage L Blueprint,10,1.28,10
"""

BARRAGE_MAN_MATS = """\
name,to_buy,buy_volume,start_amount,end_amount
Fernite Carbide,270000,2700.0,0,0
Fullerides,108000,16200.0,0,0
Morphite,1350,13.5,0,0
R.A.M.- Ammunition Tech,100,4.0,0,0
"""
BARRAGE_MAN_JOBS = """\
name,runs,days,count
Barrage L Blueprint,10,1.07,10
"""


def test_spec_invention_example(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L 10 None x10")
    assert lines(mats) == lines(BARRAGE_INV_MATS)
    assert lines(jobs) == lines(BARRAGE_INV_JOBS)


def test_spec_manual_me_te_example(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L 10 10 20 x10")
    assert lines(mats) == lines(BARRAGE_MAN_MATS)
    assert lines(jobs) == lines(BARRAGE_MAN_JOBS)


def test_deterministic_output(tmp_path):
    a = plan(tmp_path, "Barrage L 10 None x10", tag="a")
    b = plan(tmp_path, "Barrage L 10 None x10", tag="b")
    assert a == b


# ---------------------------------------------------------------------------
# Item form: {Item} {Runs} x{Jobs}, ME/TE = 0
# ---------------------------------------------------------------------------

def test_item_form(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L 10 x10")
    assert lines(mats) == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,300000,3000.0,0,0",
        "Fullerides,120000,18000.0,0,0",
        "Morphite,1500,15.0,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    # 14400s * 10 runs * (1 - 0) * (1 - 0.20) / 86400 = 1.333..
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,10,1.33,10"]


def test_item_form_defaults_runs_and_jobs(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L")
    assert lines(mats) == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,3000,30.0,0,0",
        "Fullerides,1200,180.0,0,0",
        "Morphite,15,0.15,0,0",
        "R.A.M.- Ammunition Tech,1,0.04,0,0",
    ]
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,1,0.13,1"]


def test_item_form_default_jobs(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L 10")
    d = as_dict(mats)
    assert d["Fernite Carbide"][0] == "30000"
    assert d["R.A.M.- Ammunition Tech"][0] == "10"
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,10,1.33,1"]


# ---------------------------------------------------------------------------
# Normal form: {Item} {Runs} {ME} {TE} x{Jobs}
# ---------------------------------------------------------------------------

def test_normal_form_default_jobs(tmp_path):
    mats, jobs = plan(tmp_path, "Barrage L 10 10 20")
    d = as_dict(mats)
    assert d["Fernite Carbide"][0] == "27000"
    assert d["Morphite"][0] == "135"
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,10,1.07,1"]


def test_normal_form_me_rounding_is_per_job(tmp_path):
    # 15 * 1 run * 0.9 = 13.5 -> 14 per job, 3 jobs -> 42
    mats, jobs = plan(tmp_path, "Barrage L 1 10 0 x3")
    d = as_dict(mats)
    assert d["Morphite"][0] == "42"
    assert d["Fernite Carbide"][0] == "8100"
    assert d["Fullerides"][0] == "3240"
    assert d["R.A.M.- Ammunition Tech"][0] == "3"
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,1,0.13,3"]


@pytest.mark.parametrize("te_bonus,days", [(0, "1.33"), (30, "0.93"), (20, "1.07")])
def test_te_bonus_from_config(tmp_path, te_bonus, days):
    # 14400 * 10 * (1 - 0.2) * (1 - te_bonus) / 86400
    _, jobs = plan(tmp_path, "Barrage L 10 0 20 x2", te_bonus=te_bonus)
    assert lines(jobs) == ["name,runs,days,count", f"Barrage L Blueprint,10,{days},2"]


# ---------------------------------------------------------------------------
# Invention form
# ---------------------------------------------------------------------------

def test_invention_skill_from_config(tmp_path):
    # skill 5: p = 0.4958; 10 blueprints needed -> ceil(10 / 0.4958) = 21 attempts
    mats, jobs = plan(tmp_path, "Barrage L 10 None x10", invention_skill=5)
    d = as_dict(mats)
    assert d["Datacore - Mechanical Engineering"] == ["21", "2.1", "0", "0"]
    assert d["Datacore - Nuclear Physics"] == ["21", "2.1", "0", "0"]
    assert d["Fernite Carbide"][0] == "294000"
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,10,1.28,10"]


def test_invention_default_jobs(tmp_path):
    # 1 blueprint needed -> ceil(1 / 0.4335) = 3 attempts
    mats, jobs = plan(tmp_path, "Barrage L 10 None")
    d = as_dict(mats)
    assert d["Datacore - Mechanical Engineering"][0] == "3"
    assert d["Datacore - Nuclear Physics"][0] == "3"
    assert d["Fernite Carbide"][0] == "29400"
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,10,1.28,1"]


def test_invention_blueprint_reused_across_jobs(tmp_path):
    # 2 jobs x 5 runs = 10 runs = one invented blueprint (10 max runs)
    # -> ceil(1 / 0.4335) = 3 attempts, not one blueprint per job.
    mats, jobs = plan(tmp_path, "Barrage L 5 None x2")
    d = as_dict(mats)
    assert d["Datacore - Mechanical Engineering"][0] == "3"
    assert d["Datacore - Nuclear Physics"][0] == "3"
    assert d["Fernite Carbide"][0] == "29400"
    assert d["Fullerides"][0] == "11760"
    assert d["Morphite"][0] == "148"
    assert d["R.A.M.- Ammunition Tech"][0] == "10"
    # 14400 * 5 * 0.96 * 0.8 / 86400 = 0.64
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,5,0.64,2"]


def test_invention_with_decryptor(tmp_path):
    # Attainment: runs 14, ME 1, TE 8, p(skill 3) = 0.7803
    # 14 runs x1 -> 1 blueprint -> ceil(1/0.7803) = 2 attempts
    mats, jobs = plan(tmp_path, "Barrage L 14 Attainment Decryptor x1")
    d = as_dict(mats)
    assert d["Attainment Decryptor"][0] == "2"
    assert d["Datacore - Mechanical Engineering"][0] == "2"
    # 3000 * 14 * 0.99 = 41580
    assert d["Fernite Carbide"][0] == "41580"
    # 14400 * 14 * 0.92 * 0.8 / 86400 = 1.7173
    assert lines(jobs) == ["name,runs,days,count", "Barrage L Blueprint,14,1.72,1"]


# ---------------------------------------------------------------------------
# Reverse engineering form
# ---------------------------------------------------------------------------

def test_reverse_engineering(tmp_path):
    # Intact Hull Section / None: 20 runs, ME 2, TE 4, p(skill 3) = 0.3315
    # 1 blueprint needed -> ceil(1 / 0.3315) = 4 attempts, 3 datacores each.
    mats, jobs = plan(tmp_path, "Proteus 1 None Intact Hull Section x1")
    d = as_dict(mats)
    assert d["Intact Hull Section"] == ["4", "200.0", "0", "0"]
    assert d["Datacore - Mechanical Engineering"] == ["12", "1.2", "0", "0"]
    assert d["Datacore - Plasma Physics"] == ["12", "1.2", "0", "0"]
    expected = {
        "Electromechanical Interface Nexus": "8",
        "Emergent Neurovisual Interface": "2",
        "Fullerene Intercalated Sheets": "8",
        "Fulleroferrocene Power Conduits": "3",
        "Metallofullerene Plating": "16",
        "Nanowire Composites": "21",
        "Neurovisual Output Analyzer": "2",
        "R.A.M.- Starship Tech": "15",
        "Superconducting Magnetometric Amplifier": "12",
    }
    for name, qty in expected.items():
        assert d[name][0] == qty, name
    # 300000s * 0.96 * 0.8 / 86400 = 2.666..
    assert lines(jobs) == ["name,runs,days,count", "Proteus Blueprint,1,2.67,1"]


# ---------------------------------------------------------------------------
# General file shape
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("build", [
    "Barrage L 10 None x10",
    "Barrage L 10 10 20 x10",
    "Proteus 1 None Intact Hull Section x1",
    "Proteus 5 Attainment Decryptor Malfunctioning Hull Section x3",
])
def test_csv_shape(tmp_path, build):
    mats, jobs = plan(tmp_path, build)
    m = rows(mats)
    assert m[0] == MAT_HEADER
    names = [r[0] for r in m[1:]]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    for r in m[1:]:
        assert len(r) == 5
        assert int(r[1]) > 0
        float(r[2])
    j = rows(jobs)
    assert j[0] == JOB_HEADER
    assert len(j) >= 2
    for r in j[1:]:
        assert len(r) == 4
        int(r[1]), float(r[2]), int(r[3])
