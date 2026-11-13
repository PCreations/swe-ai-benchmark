"""Acceptance tests for `plan --stocks <file> --targets <file>`.

    python industry.py plan <build> [--build-all] --config <yaml> --sde <dir>
        --output <dir> [--stocks <txt>] [--targets <txt>]

Stock / target files contain lines ``{Item Name} {Quantity}`` optionally
followed by arbitrary text.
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
TIMEOUT = 55

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]

real_sde = pytest.mark.skipif(
    not os.path.isfile(os.path.join(REAL_SDE, "invTypes.csv.bz2")),
    reason="full SDE not available",
)

SPEC_CONFIG = """\
split_days: 30

component_bpo_defaults:
  me: 10
  te: 20

te_bonus: 20
invention_skill: 3
"""


def run_plan(tmp_path, build, sde, stocks=None, targets=None, build_all=False,
             config=SPEC_CONFIG):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(config, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, PROGRAM, "plan", build]
    if build_all:
        cmd.append("--build-all")
    cmd += ["--config", str(cfg), "--sde", sde, "--output", str(out)]
    if stocks is not None:
        p = tmp_path / "stocks.txt"
        p.write_text(stocks, encoding="utf-8")
        cmd += ["--stocks", str(p)]
    if targets is not None:
        p = tmp_path / "targets.txt"
        p.write_text(targets, encoding="utf-8")
        cmd += ["--targets", str(p)]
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
    rows = list(csv.reader(read_lines(path)))
    assert rows and rows[0] == header, rows[:1]
    return rows[1:]


def material_map(out):
    rows = read_rows(out / "materials.csv", MAT_HEADER)
    names = [r[0] for r in rows]
    assert names == sorted(names), names
    assert len(names) == len(set(names)), names
    return {r[0]: (int(r[1]), float(r[2]), int(r[3]), int(r[4])) for r in rows}


def job_rows(out, name):
    return [(int(r[1]), float(r[2]), int(r[3]))
            for r in read_rows(out / "jobs.csv", JOB_HEADER) if r[0] == name]


def job_names(out):
    return {r[0] for r in read_rows(out / "jobs.csv", JOB_HEADER)}


def check_row(mats, name, to_buy, volume, start, end):
    assert name in mats, (name, sorted(mats))
    row = mats[name]
    assert row[0] == to_buy, (name, row)
    assert row[1] == pytest.approx(volume, rel=1e-9, abs=1e-6), (name, row)
    assert row[2] == start and row[3] == end, (name, row)


# ---------------------------------------------------------------- spec example

SPEC_STOCKS = """\
Fullerides 100000
Hydrogen Fuel Block 1000
Helium Fuel Block 1000
R.A.M.- Ammunition Tech 100
Rifter 100
"""

SPEC_TARGETS = """\
Rifter 10
Hydrogen Fuel Block 1000
"""

SPEC_JOBS = """\
name,runs,days,count
Barrage L Blueprint,10,1.28,10
Carbon Polymers Reaction Formula,3,0.3,1
Ceramic Powder Reaction Formula,15,1.5,1
Fernite Alloy Reaction Formula,15,1.5,1
Fernite Carbide Reaction Formula,30,3.0,1
Fulleride Reaction Formula,6,0.6,1
Hydrogen Fuel Block Blueprint,8,0.05,1
Nitrogen Fuel Block Blueprint,2,0.01,1
Platinum Technite Reaction Formula,3,0.3,1""".splitlines()

# NOTE: the spec text lists "Nitrogen Fuel Block,0,0.0,0,34", which is
# inconsistent with its own job list: 2 Nitrogen Fuel Block runs make 80
# blocks; the only consumers are Fulleride (6 runs) and Platinum Technite
# (3 runs) at 5 blocks per run = 45, leaving 35.
SPEC_MATERIALS = """\
name,to_buy,buy_volume,start_amount,end_amount
Coolant,82,61.5,0,0
Datacore - Mechanical Engineering,24,2.4,0,0
Datacore - Nuclear Physics,24,2.4,0,0
Enriched Uranium,37,27.75,0,0
Evaporite Deposits,1500,75.0,0,0
Fernite Carbide,0,0.0,0,6000
Fullerides,0,0.0,100000,400
Heavy Water,1530,612.0,0,0
Helium Fuel Block,0,0.0,1000,985
Hydrocarbons,300,15.0,0,0
Hydrogen Fuel Block,0,0.0,1000,1020
Hydrogen Isotopes,3240,97.2,0,0
Liquid Ozone,3150,1260.0,0,0
Mechanical Parts,37,27.75,0,0
Morphite,1470,14.7,0,0
Nitrogen Fuel Block,0,0.0,0,35
Nitrogen Isotopes,810,24.3,0,0
Oxygen,199,37.81,0,0
Platinum,300,15.0,0,0
R.A.M.- Ammunition Tech,0,0.0,100,0
Robotics,10,30.0,0,0
Scandium,1500,75.0,0,0
Silicates,1800,90.0,0,0
Strontium Clathrates,180,540.0,0,0
Technetium,300,15.0,0,0
Vanadium,1500,75.0,0,0""".splitlines()


@real_sde
def test_spec_example_stocks_and_targets(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", REAL_SDE,
                   stocks=SPEC_STOCKS, targets=SPEC_TARGETS, build_all=True)
    assert read_lines(out / "jobs.csv") == SPEC_JOBS
    assert read_lines(out / "materials.csv") == SPEC_MATERIALS


@real_sde
def test_spec_example_lenient_trailing_text(tmp_path):
    stocks = (
        "Fullerides 100000 bought in Jita\n"
        "Hydrogen Fuel Block 1000 hangar 3 (42 stacks)\n"
        "Helium Fuel Block 1000\t# note 77\n"
        "R.A.M.- Ammunition Tech 100 x\n"
        "Rifter 100 999\n"
    )
    targets = "Rifter 10 keep some\nHydrogen Fuel Block 1000 for POS 5\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", REAL_SDE,
                   stocks=stocks, targets=targets, build_all=True)
    assert read_lines(out / "jobs.csv") == SPEC_JOBS
    assert read_lines(out / "materials.csv") == SPEC_MATERIALS


def test_spec_example_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = run_plan(tmp_path / "a", "Barrage L 10 None x10", FIXTURE_SDE,
                 stocks="Morphite 500\n", targets="Morphite 100\n")
    b = run_plan(tmp_path / "b", "Barrage L 10 None x10", FIXTURE_SDE,
                 stocks="Morphite 500\n", targets="Morphite 100\n")
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


# ---------------------------------------------------------------- stocks only

def test_stock_partially_covers_purchase(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", FIXTURE_SDE,
                   stocks="R.A.M.- Ammunition Tech 40\n")
    mats = material_map(out)
    check_row(mats, "R.A.M.- Ammunition Tech", 60, 2.4, 40, 0)
    check_row(mats, "Morphite", 1470, 14.7, 0, 0)
    check_row(mats, "Fernite Carbide", 294000, 2940.0, 0, 0)
    assert job_rows(out, "Barrage L Blueprint") == [(10, 1.28, 10)]


def test_stock_exceeds_need(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", FIXTURE_SDE,
                   stocks="Morphite 2000\nFullerides 117600\n")
    mats = material_map(out)
    check_row(mats, "Morphite", 0, 0.0, 2000, 530)
    check_row(mats, "Fullerides", 0, 0.0, 117600, 0)
    check_row(mats, "Datacore - Nuclear Physics", 24, 2.4, 0, 0)


def test_stock_lines_with_trailing_text(tmp_path):
    stocks = ("Fernite Carbide 4000 # leftover 12 from last week\n"
              "Morphite 70 in container 2\n")
    out = run_plan(tmp_path, "Barrage L 10 None x10", FIXTURE_SDE, stocks=stocks)
    mats = material_map(out)
    check_row(mats, "Fernite Carbide", 290000, 2900.0, 4000, 0)
    check_row(mats, "Morphite", 1400, 14.0, 70, 0)


@real_sde
def test_stock_of_intermediate_removes_build_job(tmp_path):
    # Baseline build-all builds 3 Helium Fuel Block runs (100 needed, 20 left).
    out = run_plan(tmp_path, "Barrage L 10 None x10", REAL_SDE,
                   stocks="Helium Fuel Block 1000\n", build_all=True)
    assert "Helium Fuel Block Blueprint" not in job_names(out)
    mats = material_map(out)
    check_row(mats, "Helium Fuel Block", 0, 0.0, 1000, 900)
    assert "Helium Isotopes" not in mats
    assert job_rows(out, "Barrage L Blueprint") == [(10, 1.28, 10)]


# ---------------------------------------------------------------- targets only

def test_target_of_bought_item(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", FIXTURE_SDE,
                   targets="Morphite 100\n")
    mats = material_map(out)
    check_row(mats, "Morphite", 1570, 15.7, 0, 100)
    check_row(mats, "R.A.M.- Ammunition Tech", 100, 4.0, 0, 0)


def test_target_partially_held_in_stock(tmp_path):
    # Need 1470 for the build + keep 100; have 500 -> buy 1070.
    out = run_plan(tmp_path, "Barrage L 10 None x10", FIXTURE_SDE,
                   stocks="Morphite 500\n", targets="Morphite 100\n")
    mats = material_map(out)
    check_row(mats, "Morphite", 1070, 10.7, 500, 100)


def test_target_of_inventable_item_uses_no_decryptor(tmp_path):
    # Target 10 Barrage L: invention skill 3, no decryptor -> 10-run BPC with
    # ME 2 / TE 4; p = 0.4335 -> ceil(1 / 0.4335) = 3 attempts.
    # Barrage L yields 5000 units per run, so a target of 10 units needs a
    # single run (the original expectation assumed 1 unit per run).
    out = run_plan(tmp_path, "Test Blaster II 1 None x1", FIXTURE_SDE,
                   targets="Barrage L 10\n")
    mats = material_map(out)
    check_row(mats, "Datacore - Mechanical Engineering", 3, 0.3, 0, 0)
    check_row(mats, "Datacore - Nuclear Physics", 3, 0.3, 0, 0)
    check_row(mats, "Fernite Carbide", 2940, 29.4, 0, 0)
    check_row(mats, "Fullerides", 1176, 176.4, 0, 0)
    check_row(mats, "Morphite", 15, 0.15, 0, 0)
    check_row(mats, "R.A.M.- Ammunition Tech", 1, 0.04, 0, 0)
    check_row(mats, "Barrage L", 0, 0.0, 0, 5000)
    check_row(mats, "Tritanium", 10, 0.1, 0, 0)
    # 14400 s * 0.96 * 0.8 * 1 run = 0.128 days
    assert job_rows(out, "Barrage L Blueprint") == [(1, 0.13, 1)]
    assert job_rows(out, "Test Blaster II Blueprint") == [(1, 0.01, 1)]


@real_sde
def test_target_of_buildable_item_uses_component_me_te(tmp_path):
    # Target 2 Rifters (not otherwise needed): one 2-run job at ME 10 / TE 20.
    # The Rifter manufacturing time in the SDE is 6000 s (4800 s is the copy
    # time): 6000 s * 0.8 * 0.8 * 2 = 7680 s = 0.09 days.
    out = run_plan(tmp_path, "Barrage L 10 None x10", REAL_SDE,
                   targets="Rifter 2\n", build_all=True)
    assert job_rows(out, "Rifter Blueprint") == [(2, 0.09, 1)]
    mats = material_map(out)
    check_row(mats, "Rifter", 0, 0.0, 0, 2)
    # Baseline minerals (from R.A.M. job) + Rifter minerals at ME 10.
    # SDE Rifter recipe per run: 32000 / 6000 / 2500 / 500; ME 10 x 2 runs.
    assert mats["Tritanium"][0] == 501 + 57600
    assert mats["Pyerite"][0] == 400 + 10800
    assert mats["Mexallon"][0] == 200 + 4500
    assert mats["Isogen"][0] == 74 + 900
    assert job_rows(out, "Barrage L Blueprint") == [(10, 1.28, 10)]


@real_sde
def test_target_already_met_by_stock_needs_no_job(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", REAL_SDE,
                   stocks="Rifter 100\n", targets="Rifter 10\n", build_all=True)
    assert "Rifter Blueprint" not in job_names(out)
    mats = material_map(out)
    if "Rifter" in mats:
        assert mats["Rifter"][0] == 0
