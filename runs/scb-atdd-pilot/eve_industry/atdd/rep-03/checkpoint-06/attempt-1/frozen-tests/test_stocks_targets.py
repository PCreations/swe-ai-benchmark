"""Acceptance tests for `python industry.py plan ... --stocks <file> --targets <file>`.

--stocks lists items on hand (consumed before buying/building); --targets lists
stock levels to maintain at the end of the plan (built if buildable, bought
otherwise). Both files use `{Item Name} {Quantity}` lines, with anything
allowed afterwards.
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

CONFIG = """split_days: 30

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

SPEC_JOBS = "\n".join([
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
])

SPEC_MATERIALS = "\n".join([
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
    "Nitrogen Fuel Block,0,0.0,0,34",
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
])


def run_plan(tmp_path, build, stocks=None, targets=None, build_all=False,
             tag="out"):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG)
    out = tmp_path / tag
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, ENTRY, "plan", build]
    if build_all:
        cmd.append("--build-all")
    cmd += ["--config", str(cfg), "--sde", SDE, "--output", str(out)]
    if stocks is not None:
        path = tmp_path / f"{tag}_stocks.txt"
        path.write_text(stocks)
        cmd += ["--stocks", str(path)]
    if targets is not None:
        path = tmp_path / f"{tag}_targets.txt"
        path.write_text(targets)
        cmd += ["--targets", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=600)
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


def check_row(actual, name, to_buy, volume, start, end):
    assert name in actual, (name, sorted(actual))
    qty, vol, s, e = actual[name]
    assert (qty, s, e) == (to_buy, start, end), (name, actual[name])
    assert vol == pytest.approx(volume, abs=1e-6), (name, actual[name])


# ------------------------------------------------------------ spec example

def test_spec_example_stocks_and_targets(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks=SPEC_STOCKS,
                   targets=SPEC_TARGETS, build_all=True)
    assert read_text(out / "jobs.csv") == SPEC_JOBS
    assert read_text(out / "materials.csv") == SPEC_MATERIALS


def test_lines_allow_trailing_content(tmp_path):
    stocks = "\n".join([
        "Fullerides 100000 bought in Jita",
        "Hydrogen Fuel Block 1000\tin hangar",
        "Helium Fuel Block 1000 # comment",
        "R.A.M.- Ammunition Tech 100 extra 42 stuff",
        "Rifter 100 whatever",
    ]) + "\n"
    targets = "Rifter 10 keep some\nHydrogen Fuel Block 1000 for POS\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", stocks=stocks,
                   targets=targets, build_all=True)
    assert read_text(out / "jobs.csv") == SPEC_JOBS
    assert read_text(out / "materials.csv") == SPEC_MATERIALS


# ------------------------------------------------------------ stocks only

def test_stocks_reduce_purchases(tmp_path):
    stocks = "R.A.M.- Ammunition Tech 40\nMorphite 2000\nFullerides 100000\n"
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", stocks=stocks)
    mats = materials(out)
    assert sorted(mats) == ["Fernite Carbide", "Fullerides", "Morphite",
                            "R.A.M.- Ammunition Tech"]
    check_row(mats, "Fernite Carbide", 270000, 2700.0, 0, 0)
    check_row(mats, "Fullerides", 8000, 1200.0, 100000, 0)
    check_row(mats, "Morphite", 0, 0.0, 2000, 650)
    check_row(mats, "R.A.M.- Ammunition Tech", 60, 2.4, 40, 0)
    assert read_text(out / "jobs.csv") == "\n".join([
        JOB_HEADER, "Barrage L Blueprint,10,1.07,10"])


def test_stock_of_component_skips_building_it(tmp_path):
    base = run_plan(tmp_path, "Barrage L 10 None x10", build_all=True, tag="base")
    assert any(j[0] == "R.A.M.- Ammunition Tech Blueprint" for j in jobs(base))
    out = run_plan(tmp_path, "Barrage L 10 None x10", build_all=True,
                   stocks="R.A.M.- Ammunition Tech 100\n", tag="stock")
    assert all(j[0] != "R.A.M.- Ammunition Tech Blueprint" for j in jobs(out))
    check_row(materials(out), "R.A.M.- Ammunition Tech", 0, 0.0, 100, 0)


# ------------------------------------------------------------ targets

def test_target_of_buy_only_item_is_bought(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", targets="Morphite 500\n")
    mats = materials(out)
    check_row(mats, "Morphite", 1850, 18.5, 0, 500)
    check_row(mats, "Fernite Carbide", 270000, 2700.0, 0, 0)


def test_target_with_partial_stock_buys_difference(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10",
                   stocks="Morphite 2000\n", targets="Morphite 1000\n")
    check_row(materials(out), "Morphite", 350, 3.5, 2000, 1000)


def test_target_already_satisfied_by_stock_needs_nothing(tmp_path):
    base = run_plan(tmp_path, "Barrage L 10 10 20 x10", tag="base")
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10",
                   stocks="Rifter 100\n", targets="Rifter 10\n", tag="tgt")
    assert read_text(out / "jobs.csv") == read_text(base / "jobs.csv")
    mats = materials(out)
    for name, row in materials(base).items():
        assert mats[name] == row, name
    assert all(j[0] != "Rifter Blueprint" for j in jobs(out))


def test_buildable_target_is_built_with_component_me_te(tmp_path):
    base = run_plan(tmp_path, "Barrage L 10 10 20 x10", build_all=True, tag="base")
    out = run_plan(tmp_path, "Barrage L 10 10 20 x10", build_all=True,
                   targets="Rifter 2\n", tag="tgt")
    base_jobs, new_jobs = jobs(base), jobs(out)
    assert [j for j in new_jobs if j[0] != "Rifter Blueprint"] == base_jobs
    rifter = [j for j in new_jobs if j[0] == "Rifter Blueprint"]
    assert [(j[1], j[3]) for j in rifter] == [(2, 1)]
    assert rifter[0][2] == pytest.approx(0.0, abs=0.0051)

    before, after = materials(base), materials(out)
    check_row(after, "Rifter", 0, 0.0, 0, 2)
    # Rifter at ME 10, 2 runs: ceil(per_run * 2 * 0.9)
    added = {"Isogen": 810, "Mexallon": 4050, "Pyerite": 9720, "Tritanium": 51840}
    for name, extra in added.items():
        prev = before.get(name, (0, 0.0, 0, 0))[0]
        qty, vol, start, end = after[name]
        assert qty == prev + extra, (name, qty, prev, extra)
        assert vol == pytest.approx(qty * 0.01, abs=1e-6), name
        assert (start, end) == (0, 0), name
    for name, row in before.items():
        if name not in added:
            assert after[name] == row, name


def test_inventable_target_uses_no_decryptor(tmp_path):
    out = run_plan(tmp_path, "Rifter", targets="Barrage L 1\n")
    js = jobs(out)
    names = [j[0] for j in js]
    assert "Rifter Blueprint" in names
    barrage = [j for j in js if j[0] == "Barrage L Blueprint"]
    assert [(j[1], j[3]) for j in barrage] == [(1, 1)]
    mats = materials(out)
    # invented with no decryptor: ME 2
    check_row(mats, "Fernite Carbide", 2940, 29.4, 0, 0)
    check_row(mats, "Fullerides", 1176, 176.4, 0, 0)
    check_row(mats, "Morphite", 15, 0.15, 0, 0)
    check_row(mats, "R.A.M.- Ammunition Tech", 1, 0.04, 0, 0)
    check_row(mats, "Barrage L", 0, 0.0, 0, 5000)
    assert mats["Datacore - Mechanical Engineering"][0] > 0
    assert mats["Datacore - Nuclear Physics"][0] > 0
