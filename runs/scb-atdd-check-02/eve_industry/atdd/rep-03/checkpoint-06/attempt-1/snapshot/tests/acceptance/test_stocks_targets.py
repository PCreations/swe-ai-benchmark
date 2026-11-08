"""Acceptance tests for `python industry.py plan ... --stocks <file> --targets <file>`.

Only the public CLI is used. The SDE fixture lives in tests/acceptance/sde.
"""
import csv
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE = HERE / "sde"
ENTRY = ROOT / "industry.py"

MATERIALS_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOBS_HEADER = ["name", "runs", "days", "count"]

SPEC_CONFIG = """split_days: 30

component_bpo_defaults:
  me: 10
  te: 20

te_bonus: 20
invention_skill: 3
"""

SPEC_STOCKS = """Fullerides 100000
Hydrogen Fuel Block 1000
Helium Fuel Block 1000
R.A.M.- Ammunition Tech 100
Rifter 100
"""

SPEC_TARGETS = """Rifter 10
Hydrogen Fuel Block 1000
"""


def parse_csv(text):
    return [r for r in csv.reader(text.strip().splitlines()) if r]


SPEC_JOBS = parse_csv("""
Barrage L Blueprint,10,1.28,10
Carbon Polymers Reaction Formula,3,0.3,1
Ceramic Powder Reaction Formula,15,1.5,1
Fernite Alloy Reaction Formula,15,1.5,1
Fernite Carbide Reaction Formula,30,3.0,1
Fulleride Reaction Formula,6,0.6,1
Hydrogen Fuel Block Blueprint,8,0.05,1
Nitrogen Fuel Block Blueprint,2,0.01,1
Platinum Technite Reaction Formula,3,0.3,1
""")

SPEC_MATERIALS = parse_csv("""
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
""")


def run_plan(tmp_path, build, config=SPEC_CONFIG, stocks=None, targets=None,
             build_all=True):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(config, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, str(ENTRY), "plan", build]
    if build_all:
        cmd.append("--build-all")
    cmd += ["--config", str(cfg), "--sde", str(SDE), "--output", str(out)]
    if stocks is not None:
        p = tmp_path / "stocks.txt"
        p.write_text(stocks, encoding="utf-8")
        cmd += ["--stocks", str(p)]
    if targets is not None:
        p = tmp_path / "targets.txt"
        p.write_text(targets, encoding="utf-8")
        cmd += ["--targets", str(p)]
    proc = subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    assert proc.returncode == 0, (
        f"exit code {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return out


def read_rows(path):
    assert path.exists(), f"missing {path.name}"
    with open(path, encoding="utf-8", newline="") as fh:
        return [r for r in csv.reader(fh) if r]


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


def num(text):
    return float(text)


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

def test_spec_example_jobs(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    assert jobs(out) == SPEC_JOBS


def test_spec_example_materials(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    assert materials(out) == SPEC_MATERIALS


def test_lines_with_trailing_text_are_accepted(tmp_path):
    stocks = (
        "Fullerides 100000 bought in Jita\n"
        "Hydrogen Fuel Block 1000 @ hangar 3\n"
        "Helium Fuel Block 1000\tsome note\n"
        "R.A.M.- Ammunition Tech 100 x 42 extra 7\n"
        "Rifter 100 whatever\n"
    )
    targets = (
        "Rifter 10 keep a few around\n"
        "Hydrogen Fuel Block 1000 for the tower 55\n"
    )
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks=stocks, targets=targets)
    assert jobs(out) == SPEC_JOBS
    assert materials(out) == SPEC_MATERIALS


def test_output_deterministic_with_stocks_and_targets(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = run_plan(tmp_path / "a", "Barrage L 10 None x10",
                 stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    b = run_plan(tmp_path / "b", "Barrage L 10 None x10",
                 stocks=SPEC_STOCKS, targets=SPEC_TARGETS)
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


# ---------------------------------------------------------------------------
# Stocks only
# ---------------------------------------------------------------------------

def test_stocks_reduce_purchases_without_build_all(tmp_path):
    stocks = "Fullerides 100000\nR.A.M.- Ammunition Tech 100\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks=stocks,
                   build_all=False)
    m = by_name(materials(out))
    # Needed: 117600 Fullerides, 100 R.A.M.
    assert m["Fullerides"][1:] == ["17600", "2640.0", "100000", "0"]
    assert m["R.A.M.- Ammunition Tech"][1:] == ["0", "0.0", "100", "0"]
    assert m["Fernite Carbide"][1:] == ["294000", "2940.0", "0", "0"]
    assert m["Morphite"][1:] == ["1470", "14.7", "0", "0"]
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_stock_larger_than_need_leaves_remainder(tmp_path):
    stocks = "Morphite 2000\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks=stocks,
                   build_all=False)
    m = by_name(materials(out))
    assert m["Morphite"][1:] == ["0", "0.0", "2000", "530"]
    assert m["Fernite Carbide"][1:] == ["294000", "2940.0", "0", "0"]


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------

def test_target_of_unbuildable_item_is_bought(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", targets="Morphite 500\n",
                   build_all=False)
    m = by_name(materials(out))
    assert int(m["Morphite"][1]) == 1970
    assert num(m["Morphite"][2]) == 19.7
    assert num(m["Morphite"][3]) == 0
    assert num(m["Morphite"][4]) == 500
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.28", "10"]]


def test_target_of_buildable_item_is_built_with_component_me_te(tmp_path):
    # Rifter (SDE): 32000 Tritanium, 6000 Pyerite, 2500 Mexallon, 500 Isogen per
    # run, 6000 s. Component ME 10 for 2 runs; TE 20 and te_bonus 20:
    # 6000 * 0.8 * 0.8 * 2 = 7680 s = 0.09 days.
    out = run_plan(tmp_path, "Barrage L 10 10 20 x1", targets="Rifter 2\n",
                   build_all=False)
    m = by_name(materials(out))
    assert m["Rifter"][1:] == ["0", "0.0", "0", "2"]
    assert m["Tritanium"][1:3] == ["57600", "576.0"]
    assert m["Pyerite"][1:3] == ["10800", "108.0"]
    assert m["Mexallon"][1:3] == ["4500", "45.0"]
    assert m["Isogen"][1:3] == ["900", "9.0"]
    assert m["Fernite Carbide"][1:] == ["27000", "270.0", "0", "0"]
    assert jobs(out) == [
        ["Barrage L Blueprint", "10", "1.07", "1"],
        ["Rifter Blueprint", "2", "0.09", "1"],
    ]


def test_target_partially_covered_by_stock(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x1", stocks="Rifter 1\n",
                   targets="Rifter 3\n", build_all=False)
    m = by_name(materials(out))
    assert m["Rifter"][1:] == ["0", "0.0", "1", "3"]
    assert m["Tritanium"][1] == "57600"
    assert jobs(out) == [
        ["Barrage L Blueprint", "10", "1.07", "1"],
        ["Rifter Blueprint", "2", "0.09", "1"],
    ]


def test_target_fully_covered_by_stock_builds_nothing(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x1", stocks="Rifter 5\n",
                   targets="Rifter 3\n", build_all=False)
    names = [r[0] for r in materials(out)]
    assert "Tritanium" not in names
    assert jobs(out) == [["Barrage L Blueprint", "10", "1.07", "1"]]


def test_target_of_inventable_item_uses_invention(tmp_path):
    # Barrage L yields 5000 per run; target 10000 requires invented BPCs
    # (no decryptor), so more datacores than the main build alone (24).
    out = run_plan(tmp_path, "Barrage L 10 None x10",
                   targets="Barrage L 10000\n", build_all=False)
    m = by_name(materials(out))
    assert "Barrage L" in m
    assert num(m["Barrage L"][3]) == 0
    assert num(m["Barrage L"][4]) >= 10000
    assert int(m["Datacore - Mechanical Engineering"][1]) > 24
    assert int(m["Datacore - Nuclear Physics"][1]) > 24
