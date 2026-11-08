"""Acceptance tests for
`python industry.py plan <build string> --config <yaml> --sde <dir> --output <dir>`.

Only the public CLI is used. The SDE fixture lives in tests/acceptance/sde.
"""
import csv
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
ENTRY = ROOT / "industry.py"

MATERIALS_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOBS_HEADER = ["name", "runs", "days", "count"]

DEFAULT_CONFIG = "te_bonus: 20\ninvention_skill: 3\n"


def run_plan(tmp_path, build, config=DEFAULT_CONFIG):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(config, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "plan", build,
         "--config", str(cfg), "--sde", str(SDE), "--output", str(out)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return out


def read_rows(path):
    assert path.exists(), f"missing {path.name}"
    with open(path, encoding="utf-8", newline="") as fh:
        rows = [r for r in csv.reader(fh) if r]
    return rows


def materials(out):
    rows = read_rows(out / "materials.csv")
    assert rows[0] == MATERIALS_HEADER
    return rows[1:]


def jobs(out):
    rows = read_rows(out / "jobs.csv")
    assert rows[0] == JOBS_HEADER
    return rows[1:]


def by_name(rows):
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), f"duplicate names: {names}"
    assert names == sorted(names), f"not sorted by name: {names}"
    return {r[0]: r for r in rows}


def check_material(row, to_buy, volume):
    assert int(row[1]) == to_buy, row
    assert float(row[2]) == pytest.approx(volume, rel=1e-6, abs=1e-6), row
    assert float(row[3]) == 0, row
    assert float(row[4]) == 0, row


# ---------------------------------------------------------------------------
# Spec examples (exact file contents)
# ---------------------------------------------------------------------------

def test_spec_example_barrage_invention(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10")
    assert materials(out) == [
        ["Datacore - Mechanical Engineering", "24", "2.4", "0", "0"],
        ["Datacore - Nuclear Physics", "24", "2.4", "0", "0"],
        ["Fernite Carbide", "294000", "2940.0", "0", "0"],
        ["Fullerides", "117600", "17640.0", "0", "0"],
        ["Morphite", "1470", "14.7", "0", "0"],
        ["R.A.M.- Ammunition Tech", "100", "4.0", "0", "0"],
    ]
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_spec_example_barrage_manual_me_te(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    assert materials(out) == [
        ["Fernite Carbide", "270000", "2700.0", "0", "0"],
        ["Fullerides", "108000", "16200.0", "0", "0"],
        ["Morphite", "1350", "13.5", "0", "0"],
        ["R.A.M.- Ammunition Tech", "100", "4.0", "0", "0"],
    ]
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.07", "10"]]


def test_spec_example_exact_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10")
    text = (out / "jobs.csv").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text.rstrip("\n") == "name,runs,days,count\nBarrage L Blueprint,10,1.07,10"


# ---------------------------------------------------------------------------
# Build string forms
# ---------------------------------------------------------------------------

def test_item_form_assumes_me_te_zero(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 x10")
    m = by_name(materials(out))
    assert set(m) == {"Fernite Carbide", "Fullerides", "Morphite",
                      "R.A.M.- Ammunition Tech"}
    check_material(m["Fernite Carbide"], 300000, 3000.0)
    check_material(m["Fullerides"], 120000, 18000.0)
    check_material(m["Morphite"], 1500, 15.0)
    check_material(m["R.A.M.- Ammunition Tech"], 100, 4.0)
    # 240 min * 60 * (1 - 0.2) * 10 runs = 115200 s = 1.333 days
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.33", "10"]]


def test_item_form_name_only_defaults_to_one_run_one_job(tmp_path):
    out = run_plan(tmp_path, "Barrage L")
    m = by_name(materials(out))
    check_material(m["Fernite Carbide"], 3000, 30.0)
    check_material(m["Fullerides"], 1200, 180.0)
    check_material(m["Morphite"], 15, 0.15)
    check_material(m["R.A.M.- Ammunition Tech"], 1, 0.04)
    # 14400 s * 0.8 = 11520 s = 0.1333 days
    assert jobs(out) == [["Barrage L Blueprint", "1", "0.13", "1"]]


def test_item_form_missing_job_count_defaults_to_one(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10")
    m = by_name(materials(out))
    check_material(m["Fernite Carbide"], 30000, 300.0)
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.33", "1"]]


def test_normal_form_missing_job_count_defaults_to_one(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20")
    m = by_name(materials(out))
    check_material(m["Fernite Carbide"], 27000, 270.0)
    check_material(m["Fullerides"], 10800, 1620.0)
    check_material(m["Morphite"], 135, 1.35)
    check_material(m["R.A.M.- Ammunition Tech"], 10, 0.4)
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.07", "1"]]


def test_te_bonus_from_config(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10",
                   config="te_bonus: 0\ninvention_skill: 3\n")
    # 14400 s * (1 - 0.2) * (1 - 0) * 10 = 115200 s = 1.33 days
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.33", "10"]]
    m = by_name(materials(out))
    check_material(m["Fernite Carbide"], 270000, 2700.0)


def test_invention_with_decryptor(tmp_path):
    # Attainment at skill 3: p = 0.7803, runs 14, ME 1, TE 8.
    # 5 jobs x 14 runs = 70 runs = 5 invented BPs -> ceil(5 / 0.7803) = 7 attempts.
    out = run_plan(tmp_path, "Barrage L 14 Attainment Decryptor x5")
    m = by_name(materials(out))
    check_material(m["Datacore - Mechanical Engineering"], 7, 0.7)
    check_material(m["Datacore - Nuclear Physics"], 7, 0.7)
    assert int(m["Attainment Decryptor"][1]) == 7
    check_material(m["Fernite Carbide"], 207900, 2079.0)
    check_material(m["Fullerides"], 83160, 12474.0)
    check_material(m["Morphite"], 1040, 10.4)
    check_material(m["R.A.M.- Ammunition Tech"], 70, 2.8)
    # 14400 * 0.92 * 0.8 * 14 = 148377.6 s = 1.717 days
    assert jobs(out) == [["Barrage L Blueprint", "14", "1.72", "5"]]


def test_invention_skill_from_config(tmp_path):
    # skill 5: p = 0.34 * (1 + 10/30 + 5/40) = 0.49583 -> ceil(10 / p) = 21
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   config="te_bonus: 20\ninvention_skill: 5\n")
    m = by_name(materials(out))
    check_material(m["Datacore - Mechanical Engineering"], 21, 2.1)
    check_material(m["Datacore - Nuclear Physics"], 21, 2.1)
    check_material(m["Fernite Carbide"], 294000, 2940.0)
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_reverse_engineering(tmp_path):
    # Intact Hull Section, None at skill 3: p = 0.3315, 20 runs, ME 2, TE 4.
    # 1 job x 20 runs = 1 BP -> ceil(1 / 0.3315) = 4 attempts, 3 datacores each.
    out = run_plan(tmp_path, "Proteus 20 None Intact Hull Section x1")
    m = by_name(materials(out))
    assert int(m["Datacore - Mechanical Engineering"][1]) == 12
    assert int(m["Datacore - Plasma Physics"][1]) == 12
    assert int(m["Intact Hull Section"][1]) == 4
    expected = {
        "Electromechanical Interface Nexus": 157,
        "Emergent Neurovisual Interface": 40,
        "Fullerene Intercalated Sheets": 157,
        "Fulleroferrocene Power Conduits": 59,
        "Metallofullerene Plating": 314,
        "Nanowire Composites": 412,
        "Neurovisual Output Analyzer": 40,
        "R.A.M.- Starship Tech": 294,
        "Superconducting Magnetometric Amplifier": 236,
    }
    for name, qty in expected.items():
        assert int(m[name][1]) == qty, name
    for row in m.values():
        assert float(row[3]) == 0 and float(row[4]) == 0
    # 5000 min * 60 * 0.96 * 0.8 * 20 = 4608000 s = 53.33 days
    assert jobs(out) == [["Proteus Blueprint", "20", "53.33", "1"]]


def test_output_files_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = run_plan(tmp_path / "a", "Barrage L 10 None x10")
    b = run_plan(tmp_path / "b", "Barrage L 10 None x10")
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_existing_commands_still_work():
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "recipe", "Barrage L", "--sde", str(SDE)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0
    assert "ITEM: Barrage L (12775)" in proc.stdout
