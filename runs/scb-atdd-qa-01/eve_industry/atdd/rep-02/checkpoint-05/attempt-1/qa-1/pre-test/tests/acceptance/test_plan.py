"""Acceptance tests for `python industry.py plan` against the real SDE copy."""
import csv
import math

import pytest

from helpers import run_cli

MATERIALS_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOBS_HEADER = ["name", "runs", "days", "count"]


def _write_config(tmp_path, te_bonus=20, skill=3):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(f"te_bonus: {te_bonus}\ninvention_skill: {skill}\n",
                   encoding="utf-8")
    return cfg


def _plan(tmp_path, build, te_bonus=20, skill=3):
    cfg = _write_config(tmp_path, te_bonus, skill)
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", build, "--config", str(cfg), "--output", str(out))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return out


def _read_raw(path):
    text = path.read_text(encoding="utf-8")
    return [ln.rstrip("\r") for ln in text.strip("\n").split("\n")]


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    return rows[0], rows[1:]


def _check_materials(out, expected):
    """expected: list of (name, to_buy, volume_float) sorted by name."""
    header, rows = _read_csv(out / "materials.csv")
    assert header == MATERIALS_HEADER
    names = [r[0] for r in rows]
    assert names == sorted(names)
    assert len(set(names)) == len(names)
    assert [r[0] for r in rows] == [e[0] for e in expected], rows
    for row, (name, qty, vol) in zip(rows, expected):
        assert len(row) == 5, row
        assert int(row[1]) == qty, (name, row)
        assert math.isclose(float(row[2]), vol, rel_tol=1e-9, abs_tol=1e-6), (name, row)
        assert int(row[3]) == 0 and int(row[4]) == 0, row


def _check_jobs(out, expected):
    """expected: list of (name, runs, days_float, count)."""
    header, rows = _read_csv(out / "jobs.csv")
    assert header == JOBS_HEADER
    assert len(rows) == len(expected), rows
    for row, (name, runs, days, count) in zip(rows, expected):
        assert row[0] == name, row
        assert int(row[1]) == runs, row
        assert math.isclose(float(row[2]), days, abs_tol=1e-9), row
        assert int(row[3]) == count, row


# ---------------------------------------------------------------------------
# Spec examples (exact file contents)
# ---------------------------------------------------------------------------

def test_spec_example_barrage_invention(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10")
    assert _read_raw(out / "materials.csv") == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert _read_raw(out / "jobs.csv") == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.28,10",
    ]


def test_spec_example_barrage_manual_me_te(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 10 20 x10")
    assert _read_raw(out / "materials.csv") == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert _read_raw(out / "jobs.csv") == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.07,10",
    ]


# ---------------------------------------------------------------------------
# Item format (ME/TE 0)
# ---------------------------------------------------------------------------

def test_item_format_with_runs_and_jobs(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 x10")
    _check_materials(out, [
        ("Fernite Carbide", 300000, 3000.0),
        ("Fullerides", 120000, 18000.0),
        ("Morphite", 1500, 15.0),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    # 240 min * 10 runs * 0.8 = 1920 min = 1.333 days
    _check_jobs(out, [("Barrage L Blueprint", 10, 1.33, 10)])


def test_item_format_name_only_defaults_to_one_run_one_job(tmp_path):
    out = _plan(tmp_path, "Barrage L")
    _check_materials(out, [
        ("Fernite Carbide", 3000, 30.0),
        ("Fullerides", 1200, 180.0),
        ("Morphite", 15, 0.15),
        ("R.A.M.- Ammunition Tech", 1, 0.04),
    ])
    # 240 min * 0.8 = 192 min = 0.1333 days
    _check_jobs(out, [("Barrage L Blueprint", 1, 0.13, 1)])


def test_normal_format_without_job_count_defaults_to_one(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 10 20")
    _check_materials(out, [
        ("Fernite Carbide", 27000, 270.0),
        ("Fullerides", 10800, 1620.0),
        ("Morphite", 135, 1.35),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    _check_jobs(out, [("Barrage L Blueprint", 10, 1.07, 1)])


# ---------------------------------------------------------------------------
# Config handling
# ---------------------------------------------------------------------------

def test_config_te_bonus_and_invention_skill(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10", te_bonus=0, skill=5)
    # skill 5 probability 49.58% -> 10 successes need ceil(20.17) = 21 attempts
    _check_materials(out, [
        ("Datacore - Mechanical Engineering", 21, 2.1),
        ("Datacore - Nuclear Physics", 21, 2.1),
        ("Fernite Carbide", 294000, 2940.0),
        ("Fullerides", 117600, 17640.0),
        ("Morphite", 1470, 14.7),
        ("R.A.M.- Ammunition Tech", 100, 4.0),
    ])
    # 240 min * 10 * 0.96 (TE 4) * 1.0 = 2304 min = 1.6 days
    _check_jobs(out, [("Barrage L Blueprint", 10, 1.6, 10)])


# ---------------------------------------------------------------------------
# Invention with a decryptor
# ---------------------------------------------------------------------------

def test_invention_with_decryptor(tmp_path):
    out = _plan(tmp_path, "Barrage L 5 Accelerant Decryptor x2")
    # Accelerant: 52.02% at skill 3, 11 runs, ME 4, TE 14.
    # 10 runs needed; one 11-run blueprint covers both jobs -> 1 success,
    # ceil(1 / 0.5202) = 2 attempts, each consuming 1 decryptor + datacores.
    _check_materials(out, [
        ("Accelerant Decryptor", 2, 0.2),
        ("Datacore - Mechanical Engineering", 2, 0.2),
        ("Datacore - Nuclear Physics", 2, 0.2),
        ("Fernite Carbide", 28800, 288.0),
        ("Fullerides", 11520, 1728.0),
        ("Morphite", 144, 1.44),
        ("R.A.M.- Ammunition Tech", 10, 0.4),
    ])
    # 240 min * 5 * 0.86 * 0.8 = 825.6 min = 0.573 days
    _check_jobs(out, [("Barrage L Blueprint", 5, 0.57, 2)])


# ---------------------------------------------------------------------------
# Reverse engineering (Tech III)
# ---------------------------------------------------------------------------

def test_reverse_engineering_proteus(tmp_path):
    out = _plan(tmp_path, "Proteus 1 None Intact Hull Section x1")
    # Intact Hull Section, no decryptor, skill 3: 33.15%, 20 runs, ME 2, TE 4.
    # 1 success -> ceil(1 / 0.3315) = 4 attempts; 3 of each datacore per attempt.
    _check_materials(out, [
        ("Datacore - Mechanical Engineering", 12, 1.2),
        ("Datacore - Plasma Physics", 12, 1.2),
        ("Electromechanical Interface Nexus", 8, 80.0),
        ("Emergent Neurovisual Interface", 2, 40.0),
        ("Fullerene Intercalated Sheets", 8, 40.0),
        ("Fulleroferrocene Power Conduits", 3, 15.0),
        ("Intact Hull Section", 4, 200.0),
        ("Metallofullerene Plating", 16, 80.0),
        ("Nanowire Composites", 21, 105.0),
        ("Neurovisual Output Analyzer", 2, 10.0),
        ("R.A.M.- Starship Tech", 15, 0.6),
        ("Superconducting Magnetometric Amplifier", 12, 60.0),
    ])
    # 5000 min * 0.96 * 0.8 = 3840 min = 2.667 days
    _check_jobs(out, [("Proteus Blueprint", 1, 2.67, 1)])
