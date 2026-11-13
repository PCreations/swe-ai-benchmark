"""Acceptance tests for `plan --stocks <file> --targets <file>` (checkpoint 6)."""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
TIMEOUT = 55

JOB_HEADER = "name,runs,days,count"
MAT_HEADER = "name,to_buy,buy_volume,start_amount,end_amount"

CONFIG = (
    "split_days: 30\n"
    "\n"
    "component_bpo_defaults: \n"
    "  me: 10\n"
    "  te: 20\n"
    "\n"
    "te_bonus: 20\n"
    "invention_skill: 3\n"
)

EXAMPLE_STOCKS = (
    "Fullerides 100000\n"
    "Hydrogen Fuel Block 1000\n"
    "Helium Fuel Block 1000\n"
    "R.A.M.- Ammunition Tech 100\n"
    "Rifter 100\n"
)

EXAMPLE_TARGETS = (
    "Rifter 10\n"
    "Hydrogen Fuel Block 1000\n"
)

EXAMPLE_JOBS = [
    JOB_HEADER,
    "Barrage L Blueprint,10,1.28,10",
    "Carbon Polymers Reaction Formula,3,0.3,1",
    "Ceramic Powder Reaction Formula,15,1.5,1",
    "Fernite Alloy Reaction Formula,15,1.5,1",
    "Fernite Carbide Reaction Formula,30,3.0,1",
    "Fulleride Reaction Formula,6,0.6,1",
    "Hydrogen Fuel Block Blueprint,8,0.05,1",
    "Nitrogen Fuel Block Blueprint,2,0.01,1",
    "Platinum Technite Reaction Formula,3,0.3,1",
]

EXAMPLE_MATS = [
    MAT_HEADER,
    "Coolant,82,61.5,0,0",
    "Datacore - Mechanical Engineering,24,2.4,0,0",
    "Datacore - Nuclear Physics,24,2.4,0,0",
    "Enriched Uranium,37,27.75,0,0",
    "Evaporite Deposits,1500,75.0,0,0",
    "Fernite Carbide,0,0.0,0,6000",
    "Fullerides,0,0.0,100000,400",
    "Heavy Water,1530,612.0,0,0",
    "Helium Fuel Block,0,0.0,1000,985",
    "Hydrocarbons,300,15.0,0,0",
    "Hydrogen Fuel Block,0,0.0,1000,1020",
    "Hydrogen Isotopes,3240,97.2,0,0",
    "Liquid Ozone,3150,1260.0,0,0",
    "Mechanical Parts,37,27.75,0,0",
    "Morphite,1470,14.7,0,0",
    # Spec example prints 34, but its own jobs give 2 runs x 40 = 80 produced and
    # (6 Fulleride + 3 Platinum Technite) x 5 = 45 consumed -> 35 left over.
    "Nitrogen Fuel Block,0,0.0,0,35",
    "Nitrogen Isotopes,810,24.3,0,0",
    "Oxygen,199,37.81,0,0",
    "Platinum,300,15.0,0,0",
    "R.A.M.- Ammunition Tech,0,0.0,100,0",
    "Robotics,10,30.0,0,0",
    "Scandium,1500,75.0,0,0",
    "Silicates,1800,90.0,0,0",
    "Strontium Clathrates,180,540.0,0,0",
    "Technetium,300,15.0,0,0",
    "Vanadium,1500,75.0,0,0",
]


def run_plan(tmp_path, build, stocks=None, targets=None, build_all=True,
             config=CONFIG, name="out"):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(config)
    out = tmp_path / name
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, str(ROOT / "industry.py"), "plan", build,
           "--config", str(cfg), "--sde", str(SDE), "--output", str(out)]
    if stocks is not None:
        p = tmp_path / ("stocks_%s.txt" % name)
        p.write_text(stocks)
        cmd += ["--stocks", str(p)]
    if targets is not None:
        p = tmp_path / ("targets_%s.txt" % name)
        p.write_text(targets)
        cmd += ["--targets", str(p)]
    if build_all:
        cmd.append("--build-all")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out


def lines(path):
    assert path.exists(), "missing %s" % path
    return [l.strip() for l in path.read_text().strip().splitlines() if l.strip()]


def mats(out):
    with open(out / "materials.csv", newline="") as fh:
        rows = [r for r in csv.reader(fh) if r]
    assert ",".join(rows[0]) == MAT_HEADER
    names = [r[0] for r in rows[1:]]
    assert names == sorted(names), names
    return {r[0]: r[1:] for r in rows[1:]}


def jobs(out):
    with open(out / "jobs.csv", newline="") as fh:
        rows = [r for r in csv.reader(fh) if r]
    assert ",".join(rows[0]) == JOB_HEADER
    return rows[1:]


def mat(m, name):
    assert name in m, (name, sorted(m))
    to_buy, vol, start, end = m[name]
    return int(to_buy), float(vol), int(float(start)), int(float(end))


# ---------------------------------------------------------------- spec example

def test_spec_example_jobs(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", EXAMPLE_STOCKS, EXAMPLE_TARGETS)
    assert lines(out / "jobs.csv") == EXAMPLE_JOBS


def test_spec_example_materials(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", EXAMPLE_STOCKS, EXAMPLE_TARGETS)
    assert lines(out / "materials.csv") == EXAMPLE_MATS


def test_spec_example_lenient_trailing_content(tmp_path):
    stocks = (
        "Fullerides 100000 some trailing notes here\n"
        "Hydrogen Fuel Block 1000\tin hangar 3\n"
        "Helium Fuel Block 1000 x y z 42\n"
        "R.A.M.- Ammunition Tech 100 # comment\n"
        "Rifter 100 anything, at all\n"
    )
    targets = (
        "Rifter 10 keep a few around\n"
        "Hydrogen Fuel Block 1000 2000 3000\n"
    )
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks, targets)
    assert lines(out / "jobs.csv") == EXAMPLE_JOBS
    assert lines(out / "materials.csv") == EXAMPLE_MATS


def test_spec_example_deterministic(tmp_path):
    a = run_plan(tmp_path, "Barrage L 10 None x10", EXAMPLE_STOCKS, EXAMPLE_TARGETS, name="a")
    b = run_plan(tmp_path, "Barrage L 10 None x10", EXAMPLE_STOCKS, EXAMPLE_TARGETS, name="b")
    assert (a / "jobs.csv").read_text() == (b / "jobs.csv").read_text()
    assert (a / "materials.csv").read_text() == (b / "materials.csv").read_text()


# ---------------------------------------------------------------- stocks only

def test_stocks_reduce_purchases_without_build_all(tmp_path):
    # Without stock: Fernite Carbide 270000, Fullerides 108000, Morphite 1350, RAM 100.
    stocks = "Fernite Carbide 100000\nR.A.M.- Ammunition Tech 500\n"
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", stocks=stocks, build_all=False)
    m = mats(out)
    assert mat(m, "Fernite Carbide") == (170000, pytest.approx(1700.0), 100000, 0)
    assert mat(m, "R.A.M.- Ammunition Tech") == (0, pytest.approx(0.0), 500, 400)
    assert mat(m, "Fullerides") == (108000, pytest.approx(16200.0), 0, 0)
    assert mat(m, "Morphite") == (1350, pytest.approx(13.5), 0, 0)
    assert lines(out / "jobs.csv") == [JOB_HEADER, "Barrage L Blueprint,10,1.07,10"]


def test_empty_stocks_and_targets_unchanged(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", stocks="", targets="",
                   build_all=False)
    assert lines(out / "materials.csv") == [
        MAT_HEADER,
        "Fernite Carbide,270000,2700.0,0,0",
        "Fullerides,108000,16200.0,0,0",
        "Morphite,1350,13.5,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert lines(out / "jobs.csv") == [JOB_HEADER, "Barrage L Blueprint,10,1.07,10"]


# ---------------------------------------------------------------- targets

def test_target_buildable_item_is_built_with_component_defaults(tmp_path):
    # Rifter built with ME10/TE20 (component defaults): 10 runs, 0.44 days.
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", targets="Rifter 10\n",
                   build_all=False)
    assert lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Barrage L Blueprint,10,1.07,10",
        "Rifter Blueprint,10,0.44,1",
    ]
    m = mats(out)
    assert mat(m, "Tritanium") == (288000, pytest.approx(2880.0), 0, 0)
    assert mat(m, "Pyerite") == (54000, pytest.approx(540.0), 0, 0)
    assert mat(m, "Mexallon") == (22500, pytest.approx(225.0), 0, 0)
    assert mat(m, "Isogen") == (4500, pytest.approx(45.0), 0, 0)
    assert mat(m, "Fernite Carbide") == (270000, pytest.approx(2700.0), 0, 0)
    assert mat(m, "Rifter")[0] == 0
    assert mat(m, "Rifter")[2:] == (0, 10)


def test_target_already_met_by_stock_needs_nothing(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", stocks="Rifter 100\n",
                   targets="Rifter 10\n", build_all=False)
    assert lines(out / "jobs.csv") == [JOB_HEADER, "Barrage L Blueprint,10,1.07,10"]
    m = mats(out)
    for name in ("Tritanium", "Pyerite", "Mexallon", "Isogen"):
        assert name not in m or mat(m, name)[0] == 0


def test_target_buy_only_item_is_bought(tmp_path):
    # Morphite is not buildable: target adds to purchases.
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", targets="Morphite 100\n",
                   build_all=False)
    m = mats(out)
    to_buy, vol, start, end = mat(m, "Morphite")
    assert to_buy == 1450
    assert vol == pytest.approx(14.5)
    assert (start, end) == (0, 100)


def test_target_buy_only_item_partially_stocked(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", stocks="Morphite 1000\n",
                   targets="Morphite 100\n", build_all=False)
    to_buy, vol, start, end = mat(mats(out), "Morphite")
    assert to_buy == 450
    assert vol == pytest.approx(4.5)
    assert (start, end) == (1000, 100)


def test_target_inventable_item_uses_invention(tmp_path):
    # A T2 target is invented (no decryptor) and built; datacores get bought.
    out = run_plan(tmp_path, "Rifter 10 10 20 x1", targets="Barrage L 1000\n",
                   build_all=False)
    names = [r[0] for r in jobs(out)]
    assert "Barrage L Blueprint" in names
    assert "Rifter Blueprint" in names
    m = mats(out)
    assert mat(m, "Datacore - Mechanical Engineering")[0] > 0
    assert mat(m, "Datacore - Nuclear Physics")[0] > 0
    assert mat(m, "Barrage L")[2] == 0
    assert mat(m, "Barrage L")[3] >= 1000
