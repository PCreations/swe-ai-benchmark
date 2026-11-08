"""Acceptance tests for `industry.py plan` (checkpoint 4)."""
import csv
import io
import math

import pytest

from conftest import SDE_DIR, run_cli

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]


def _read_rows(path):
    assert path.exists(), f"missing output file {path}"
    text = path.read_text(encoding="utf-8")
    rows = list(csv.reader(io.StringIO(text, newline=None)))
    rows = [r for r in rows if r]  # ignore trailing blank lines
    return rows


@pytest.fixture
def plan(tmp_path):
    counter = {"n": 0}

    def _go(build, te_bonus=20, invention_skill=3):
        counter["n"] += 1
        base = tmp_path / f"run{counter['n']}"
        base.mkdir()
        cfg = base / "config.yaml"
        cfg.write_text(
            f"te_bonus: {te_bonus}\ninvention_skill: {invention_skill}\n",
            encoding="utf-8",
        )
        out = base / "out"
        out.mkdir()
        proc = run_cli(
            "plan", build,
            "--config", str(cfg),
            "--sde", str(SDE_DIR),
            "--output", str(out),
        )
        assert proc.returncode == 0, (
            f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        mats = _read_rows(out / "materials.csv")
        jobs = _read_rows(out / "jobs.csv")
        assert mats[0] == MAT_HEADER, mats[0]
        assert jobs[0] == JOB_HEADER, jobs[0]
        return mats[1:], jobs[1:]

    return _go


def mat_map(rows):
    """name -> (to_buy:int, buy_volume:float, start:int, end:int)"""
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), f"duplicated names: {names}"
    assert names == sorted(names), f"materials not sorted by name: {names}"
    res = {}
    for r in rows:
        assert len(r) == 5, r
        res[r[0]] = (int(r[1]), float(r[2]), int(r[3]), int(r[4]))
    return res


def assert_materials(rows, expected):
    """expected: dict name -> (to_buy, volume_per_unit)"""
    got = mat_map(rows)
    assert set(got) == set(expected), (sorted(got), sorted(expected))
    for name, (qty, unit_vol) in expected.items():
        to_buy, vol, start, end = got[name]
        assert to_buy == qty, (name, to_buy, qty)
        assert math.isclose(vol, qty * unit_vol, rel_tol=1e-6, abs_tol=1e-6), (
            name, vol, qty * unit_vol)
        assert start == 0 and end == 0, (name, start, end)


# ---------------------------------------------------------------------------
# Spec examples (exact text)
# ---------------------------------------------------------------------------

def test_spec_barrage_invention_exact(plan):
    mats, jobs = plan("Barrage L 10 None x10")
    assert mats == [
        ["Datacore - Mechanical Engineering", "24", "2.4", "0", "0"],
        ["Datacore - Nuclear Physics", "24", "2.4", "0", "0"],
        ["Fernite Carbide", "294000", "2940.0", "0", "0"],
        ["Fullerides", "117600", "17640.0", "0", "0"],
        ["Morphite", "1470", "14.7", "0", "0"],
        ["R.A.M.- Ammunition Tech", "100", "4.0", "0", "0"],
    ]
    assert jobs == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_spec_barrage_manual_me_te_exact(plan):
    mats, jobs = plan("Barrage L 10 10 20 x10")
    assert mats == [
        ["Fernite Carbide", "270000", "2700.0", "0", "0"],
        ["Fullerides", "108000", "16200.0", "0", "0"],
        ["Morphite", "1350", "13.5", "0", "0"],
        ["R.A.M.- Ammunition Tech", "100", "4.0", "0", "0"],
    ]
    assert jobs == [["Barrage L Blueprint", "10", "1.07", "10"]]


# ---------------------------------------------------------------------------
# Item / normal formats
# ---------------------------------------------------------------------------

BARRAGE_VOL = {
    "Fernite Carbide": 0.01,
    "Fullerides": 0.15,
    "Morphite": 0.01,
    "R.A.M.- Ammunition Tech": 0.04,
}


def barrage_expected(**qty):
    names = {
        "fernite": "Fernite Carbide",
        "fullerides": "Fullerides",
        "morphite": "Morphite",
        "ram": "R.A.M.- Ammunition Tech",
    }
    return {names[k]: (v, BARRAGE_VOL[names[k]]) for k, v in qty.items()}


def test_item_format_assumes_me_te_zero(plan):
    mats, jobs = plan("Barrage L 10 x10")
    assert_materials(mats, barrage_expected(
        fernite=300000, fullerides=120000, morphite=1500, ram=100))
    assert len(jobs) == 1
    name, runs, days, count = jobs[0]
    assert (name, runs, count) == ("Barrage L Blueprint", "10", "10")
    assert float(days) == pytest.approx(1.33, abs=0.005)


def test_item_format_only_name_defaults_to_one_run_one_job(plan):
    mats, jobs = plan("Barrage L")
    assert_materials(mats, barrage_expected(
        fernite=3000, fullerides=1200, morphite=15, ram=1))
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "1", "1")


def test_item_format_without_job_count_defaults_to_one_job(plan):
    mats, jobs = plan("Barrage L 7")
    assert_materials(mats, barrage_expected(
        fernite=21000, fullerides=8400, morphite=105, ram=7))
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "7", "1")


def test_normal_format_without_job_count_defaults_to_one_job(plan):
    mats, jobs = plan("Barrage L 10 10 20")
    assert_materials(mats, barrage_expected(
        fernite=27000, fullerides=10800, morphite=135, ram=10))
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "10", "1")


def test_normal_format_me_rounding_is_per_job(plan):
    # 1 run at ME10: Morphite 15*0.9 = 13.5 -> 14 per job, times 3 jobs.
    mats, jobs = plan("Barrage L 1 10 0 x3")
    assert_materials(mats, barrage_expected(
        fernite=8100, fullerides=3240, morphite=42, ram=3))
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "1", "3")


def test_te_bonus_from_config_affects_days(plan):
    # TE 20 with te_bonus 0 equals TE 0 with te_bonus 20 (factor 0.8).
    _, jobs = plan("Barrage L 10 10 20 x10", te_bonus=0)
    assert len(jobs) == 1
    assert float(jobs[0][2]) == pytest.approx(1.33, abs=0.005)
    _, jobs = plan("Barrage L 10 10 0 x10", te_bonus=20)
    assert float(jobs[0][2]) == pytest.approx(1.33, abs=0.005)
    _, jobs = plan("Barrage L 10 10 0 x10", te_bonus=0)
    assert float(jobs[0][2]) == pytest.approx(1.67, abs=0.005)


def test_days_has_two_decimals(plan):
    _, jobs = plan("Barrage L 10 10 20 x10")
    days = jobs[0][2]
    assert "." in days and len(days.split(".")[1]) <= 2, days


# ---------------------------------------------------------------------------
# Invention
# ---------------------------------------------------------------------------

def test_invention_skill_from_config(plan):
    # skill 5 -> 49.58%: ceil(10 / 0.4958) = 21 attempts.
    mats, jobs = plan("Barrage L 10 None x10", invention_skill=5)
    got = mat_map(mats)
    assert got["Datacore - Mechanical Engineering"][0] == 21
    assert got["Datacore - Nuclear Physics"][0] == 21
    assert got["Datacore - Nuclear Physics"][1] == pytest.approx(2.1)
    assert got["Fernite Carbide"][0] == 294000
    assert jobs == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_invention_with_decryptor(plan):
    # Accelerant: runs 11, ME 4, TE 14, prob 52.02% at skill 3.
    # 5 BPs needed -> ceil(5 / 0.5202) = 10 attempts.
    mats, jobs = plan("Barrage L 11 Accelerant Decryptor x5")
    expected = barrage_expected(
        fernite=31680 * 5, fullerides=12672 * 5, morphite=159 * 5, ram=55)
    expected["Datacore - Mechanical Engineering"] = (10, 0.1)
    expected["Datacore - Nuclear Physics"] = (10, 0.1)
    expected["Accelerant Decryptor"] = (10, 0.1)
    assert_materials(mats, expected)
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "11", "5")


def test_invented_blueprints_shared_across_jobs(plan):
    # 4 jobs x 5 runs = 20 runs; invented BP has 10 runs -> 2 BPs needed.
    # ceil(2 / 0.4335) = 5 attempts.
    mats, jobs = plan("Barrage L 5 None x4")
    expected = barrage_expected(
        fernite=14700 * 4, fullerides=5880 * 4, morphite=74 * 4, ram=20)
    expected["Datacore - Mechanical Engineering"] = (5, 0.1)
    expected["Datacore - Nuclear Physics"] = (5, 0.1)
    assert_materials(mats, expected)
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Barrage L Blueprint", "5", "4")


# ---------------------------------------------------------------------------
# Reverse engineering
# ---------------------------------------------------------------------------

def test_reverse_engineering_with_relic(plan):
    # Malfunctioning Hull Section, no decryptor: 10 runs, ME 2, p=26.78%.
    # 1 BP -> ceil(1 / 0.2678) = 4 attempts, 3 of each datacore per attempt.
    mats, jobs = plan("Proteus 10 None Malfunctioning Hull Section x1")
    expected = {
        "Electromechanical Interface Nexus": (79, 10.0),
        "Emergent Neurovisual Interface": (20, 20.0),
        "Fullerene Intercalated Sheets": (79, 5.0),
        "Fulleroferrocene Power Conduits": (30, 5.0),
        "Metallofullerene Plating": (157, 5.0),
        "Nanowire Composites": (206, 5.0),
        "Neurovisual Output Analyzer": (20, 5.0),
        "R.A.M.- Starship Tech": (147, 0.04),
        "Superconducting Magnetometric Amplifier": (118, 5.0),
        "Datacore - Mechanical Engineering": (12, 0.1),
        "Datacore - Plasma Physics": (12, 0.1),
        "Malfunctioning Hull Section": (4, 50.0),
    }
    assert_materials(mats, expected)
    assert len(jobs) == 1
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Proteus Blueprint", "10", "1")


def test_reverse_engineering_without_job_count(plan):
    mats, jobs = plan("Proteus 10 None Malfunctioning Hull Section")
    got = mat_map(mats)
    assert got["Malfunctioning Hull Section"][0] == 4
    assert got["Nanowire Composites"][0] == 206
    assert (jobs[0][0], jobs[0][1], jobs[0][3]) == ("Proteus Blueprint", "10", "1")
