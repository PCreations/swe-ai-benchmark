"""Acceptance tests for `plan --stocks` / `plan --targets`."""
import csv
import io

from conftest import SDE_DIR, run_cli

CONFIG = """\
split_days: 30

component_bpo_defaults:
  me: 10
  te: 20

te_bonus: 20
invention_skill: 3
"""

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
Platinum Technite Reaction Formula,3,0.3,1
"""

# NOTE: the specification text lists "Nitrogen Fuel Block,0,0.0,0,34". That
# row is inconsistent with the rest of the example: the listed jobs build
# 2 runs x 40 = 80 Nitrogen Fuel Blocks and consume 6 x 5 (Fulleride) +
# 3 x 5 (Platinum Technite) = 45, with no stock, so the end amount is 35 under
# the same start + built - consumed accounting that every other row satisfies
# (e.g. Helium 1000 - 15 = 985, Hydrogen 1000 + 320 - 300 = 1020).
SPEC_MATS = """\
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
Vanadium,1500,75.0,0,0
"""


def lines(text):
    return [l.rstrip("\r") for l in text.strip().splitlines()]


def rows(text):
    return list(csv.reader(io.StringIO(text.strip())))


def mat_rows(text):
    return {r[0]: r[1:] for r in rows(text)[1:]}


def job_runs(text, name):
    return sum(int(r[1]) * int(r[3]) for r in rows(text)[1:] if r[0] == name)


def run_plan(tmp_path, tag, build="Barrage L 10 None x10", stocks=None,
             targets=None, build_all=True):
    base = tmp_path / tag
    base.mkdir()
    cfg = base / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    out = base / "out"
    out.mkdir()
    args = ["plan", build, "--config", str(cfg), "--sde", str(SDE_DIR),
            "--output", str(out)]
    if build_all:
        args.append("--build-all")
    if stocks is not None:
        p = base / "stocks.txt"
        p.write_text(stocks, encoding="utf-8")
        args += ["--stocks", str(p)]
    if targets is not None:
        p = base / "targets.txt"
        p.write_text(targets, encoding="utf-8")
        args += ["--targets", str(p)]
    proc = run_cli(*args)
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return ((out / "materials.csv").read_text(encoding="utf-8"),
            (out / "jobs.csv").read_text(encoding="utf-8"))


def test_spec_example(tmp_path):
    mats, jobs = run_plan(tmp_path, "spec", stocks=SPEC_STOCKS,
                          targets=SPEC_TARGETS)
    assert lines(jobs) == lines(SPEC_JOBS)
    assert lines(mats) == lines(SPEC_MATS)


def test_spec_example_deterministic(tmp_path):
    a = run_plan(tmp_path, "a", stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    b = run_plan(tmp_path, "b", stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    assert a == b


def test_lenient_trailing_content(tmp_path):
    stocks = (
        "Fullerides 100000 units in jita hangar\n"
        "Hydrogen Fuel Block 1000 # comment\n"
        "Helium Fuel Block 1000\textra\tcolumns 42\n"
        "R.A.M.- Ammunition Tech 100 x\n"
        "Rifter 100 anything goes here 7\n"
    )
    targets = "Rifter 10 keep some around\nHydrogen Fuel Block 1000 min level\n"
    mats, jobs = run_plan(tmp_path, "lenient", stocks=stocks, targets=targets)
    assert lines(jobs) == lines(SPEC_JOBS)
    assert lines(mats) == lines(SPEC_MATS)


def test_stocks_only_consumes_stockpile(tmp_path):
    mats, jobs = run_plan(tmp_path, "s", stocks="Hydrogen Fuel Block 1000\n")
    m = mat_rows(mats)
    # 300 Hydrogen Fuel Blocks are consumed by the reactions.
    assert m["Hydrogen Fuel Block"] == ["0", "0.0", "1000", "700"]
    assert job_runs(jobs, "Hydrogen Fuel Block Blueprint") == 0
    # Unrelated parts of the plan are unchanged.
    assert job_runs(jobs, "Barrage L Blueprint") == 100
    assert m["Morphite"] == ["1470", "14.7", "0", "0"]
    assert m["Helium Fuel Block"] == ["0", "0.0", "0", "20"]


def test_stocks_fully_cover_component(tmp_path):
    mats, jobs = run_plan(tmp_path, "ram",
                          stocks="R.A.M.- Ammunition Tech 100\n")
    m = mat_rows(mats)
    assert m["R.A.M.- Ammunition Tech"] == ["0", "0.0", "100", "0"]
    assert job_runs(jobs, "R.A.M.- Ammunition Tech Blueprint") == 0


def test_targets_only_builds_extra(tmp_path):
    mats, jobs = run_plan(tmp_path, "t", targets="Hydrogen Fuel Block 1000\n")
    m = mat_rows(mats)
    # 300 consumed + 1000 target = 1300 -> 33 runs of 40 = 1320.
    assert job_runs(jobs, "Hydrogen Fuel Block Blueprint") == 33
    assert m["Hydrogen Fuel Block"] == ["0", "0.0", "0", "1020"]


def test_target_of_bought_item_is_purchased(tmp_path):
    mats, _ = run_plan(tmp_path, "buy", targets="Morphite 100\n")
    m = mat_rows(mats)
    assert m["Morphite"] == ["1570", "15.7", "0", "100"]


def test_target_satisfied_by_stock_buys_nothing(tmp_path):
    mats, _ = run_plan(tmp_path, "sat", stocks="Morphite 2000\n",
                       targets="Morphite 500\n")
    m = mat_rows(mats)
    assert m["Morphite"] == ["0", "0.0", "2000", "530"]


def test_target_partially_covered_by_stock(tmp_path):
    mats, _ = run_plan(tmp_path, "part", stocks="Morphite 1000\n",
                       targets="Morphite 500\n")
    m = mat_rows(mats)
    # need 1470 + 500, have 1000 -> buy 970
    assert m["Morphite"] == ["970", "9.7", "1000", "500"]


def test_buildable_target_creates_job(tmp_path):
    mats, jobs = run_plan(tmp_path, "rifter", targets="Rifter 10\n")
    m = mat_rows(mats)
    assert job_runs(jobs, "Rifter Blueprint") == 10
    assert m["Rifter"][2:] == ["0", "10"]
    assert m["Rifter"][0] == "0"


def test_csv_shape_with_stocks_and_targets(tmp_path):
    mats, jobs = run_plan(tmp_path, "shape", stocks=SPEC_STOCKS,
                          targets=SPEC_TARGETS + "Morphite 5\n")
    m = rows(mats)
    assert m[0] == ["name", "to_buy", "buy_volume", "start_amount",
                    "end_amount"]
    names = [x[0] for x in m[1:]]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    j = rows(jobs)
    assert j[0] == ["name", "runs", "days", "count"]
