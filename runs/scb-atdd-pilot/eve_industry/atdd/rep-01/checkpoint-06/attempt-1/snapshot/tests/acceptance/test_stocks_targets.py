"""Acceptance tests for

`python industry.py plan <build> [--build-all] --stocks <file> --targets <file>
    --config <yaml> --sde <dir> --output <dir>`

`--stocks` lists items on hand (`{Item Name} {Quantity} ...anything`),
`--targets` lists stock levels to maintain (same format). Buildable targets
are built, others are bought.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SDE = os.path.join(HERE, "sde")
ENTRY = os.path.join(ROOT, "industry.py")
DATA = os.path.join(HERE, "stock_data")

CONFIG = """split_days: 30

component_bpo_defaults:
  me: 10
  te: 20

te_bonus: 20
invention_skill: 3
"""


def run_plan(tmp_path, build, stocks=None, targets=None, build_all=True,
             stocks_text=None, targets_text=None):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG)
    out = tmp_path / "out"
    out.mkdir()
    cmd = [sys.executable, ENTRY, "plan", build]
    if build_all:
        cmd.append("--build-all")
    if stocks_text is not None:
        p = tmp_path / "stocks.txt"
        p.write_text(stocks_text)
        stocks = str(p)
    if targets_text is not None:
        p = tmp_path / "targets.txt"
        p.write_text(targets_text)
        targets = str(p)
    if stocks is not None:
        cmd += ["--stocks", stocks]
    if targets is not None:
        cmd += ["--targets", targets]
    cmd += ["--config", str(cfg), "--sde", SDE, "--output", str(out)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          timeout=600)
    assert proc.returncode == 0, "exit %d\nstdout:\n%s\nstderr:\n%s" % (
        proc.returncode, proc.stdout, proc.stderr)
    return out


def lines(path):
    assert path.exists(), "%s was not created" % path
    return [l for l in path.read_text().splitlines() if l.strip()]


def rows_by_name(path):
    result = {}
    for line in lines(path)[1:]:
        parts = line.split(",")
        result[parts[0]] = parts[1:]
    return result


EXAMPLE_JOBS = """name,runs,days,count
Barrage L Blueprint,10,1.28,10
Carbon Polymers Reaction Formula,3,0.3,1
Ceramic Powder Reaction Formula,15,1.5,1
Fernite Alloy Reaction Formula,15,1.5,1
Fernite Carbide Reaction Formula,30,3.0,1
Fulleride Reaction Formula,6,0.6,1
Hydrogen Fuel Block Blueprint,8,0.05,1
Nitrogen Fuel Block Blueprint,2,0.01,1
Platinum Technite Reaction Formula,3,0.3,1""".splitlines()

EXAMPLE_MATERIALS = """name,to_buy,buy_volume,start_amount,end_amount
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
Nitrogen Fuel Block,0,0.0,0,34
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


# ------------------------------------------------------- spec example -------

def test_spec_example_jobs(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   os.path.join(DATA, "stocks.txt"),
                   os.path.join(DATA, "targets.txt"))
    assert lines(out / "jobs.csv") == EXAMPLE_JOBS


def test_spec_example_materials(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   os.path.join(DATA, "stocks.txt"),
                   os.path.join(DATA, "targets.txt"))
    assert lines(out / "materials.csv") == EXAMPLE_MATERIALS


def test_lenient_trailing_content_in_stock_and_target_lines(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   os.path.join(DATA, "stocks_lenient.txt"),
                   os.path.join(DATA, "targets_lenient.txt"))
    assert lines(out / "jobs.csv") == EXAMPLE_JOBS
    assert lines(out / "materials.csv") == EXAMPLE_MATERIALS


# ------------------------------------------------------- stocks only --------

def test_stocks_only_consumes_stockpile(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   os.path.join(DATA, "stocks.txt"))
    mats = rows_by_name(out / "materials.csv")
    # stock covers part of the fullerides: only 6 reaction runs needed
    assert mats["Fullerides"] == ["0", "0.0", "100000", "400"]
    # R.A.M. fully covered by stock: nothing bought or built
    assert mats["R.A.M.- Ammunition Tech"] == ["0", "0.0", "100", "0"]
    # hydrogen blocks consumed from stock (300 used), none built
    assert mats["Hydrogen Fuel Block"] == ["0", "0.0", "1000", "700"]
    jobs = lines(out / "jobs.csv")
    names = [j.split(",")[0] for j in jobs[1:]]
    assert "Hydrogen Fuel Block Blueprint" not in names
    assert "R.A.M.- Ammunition Tech Blueprint" not in names
    assert "Fulleride Reaction Formula,6,0.6,1" in jobs
    assert "Barrage L Blueprint,10,1.28,10" in jobs


# ------------------------------------------------------- targets ------------

def test_target_for_non_buildable_item_is_bought(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   os.path.join(DATA, "stocks.txt"),
                   targets_text="Rifter 10\nHydrogen Fuel Block 1000\n"
                                "Morphite 100\n")
    mats = rows_by_name(out / "materials.csv")
    # 1470 consumed by the build plus 100 to reach the stock target
    assert mats["Morphite"] == ["1570", "15.7", "0", "100"]
    # rest of the plan is unchanged by the bought target
    assert lines(out / "jobs.csv") == EXAMPLE_JOBS


def test_empty_stock_and_target_files_keep_build_all_behaviour(tmp_path):
    sys.path.insert(0, HERE)
    from test_build_all import BARRAGE_MATERIALS, BARRAGE_JOBS_SPLIT30
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   stocks_text="", targets_text="")
    assert lines(out / "materials.csv") == BARRAGE_MATERIALS
    assert lines(out / "jobs.csv") == BARRAGE_JOBS_SPLIT30
