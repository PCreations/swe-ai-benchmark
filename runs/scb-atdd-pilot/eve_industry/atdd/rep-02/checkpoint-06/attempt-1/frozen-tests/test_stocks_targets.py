"""Acceptance tests for `plan ... --stocks <file> --targets <file>`.

Uses only the public CLI. The SDE fixture lives in tests/acceptance/sde.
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

SPEC_JOBS = """name,runs,days,count
Barrage L Blueprint,10,1.28,10
Carbon Polymers Reaction Formula,3,0.3,1
Ceramic Powder Reaction Formula,15,1.5,1
Fernite Alloy Reaction Formula,15,1.5,1
Fernite Carbide Reaction Formula,30,3.0,1
Fulleride Reaction Formula,6,0.6,1
Hydrogen Fuel Block Blueprint,8,0.05,1
Nitrogen Fuel Block Blueprint,2,0.01,1
Platinum Technite Reaction Formula,3,0.3,1""".splitlines()

SPEC_MATERIALS = """name,to_buy,buy_volume,start_amount,end_amount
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

PLAIN_CONFIG = "te_bonus: 20\ninvention_skill: 3\n"


def run_plan(workdir, build, config_text, stocks=None, targets=None,
             build_all=False):
    workdir.mkdir(parents=True, exist_ok=True)
    cfg = workdir / "config.yaml"
    cfg.write_text(config_text)
    out = workdir / "out"
    out.mkdir(exist_ok=True)
    cmd = [sys.executable, ENTRY, "plan", build, "--config", str(cfg),
           "--sde", SDE, "--output", str(out)]
    if stocks is not None:
        p = workdir / "stocks.txt"
        p.write_text(stocks)
        cmd += ["--stocks", str(p)]
    if targets is not None:
        p = workdir / "targets.txt"
        p.write_text(targets)
        cmd += ["--targets", str(p)]
    if build_all:
        cmd.append("--build-all")
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return out


def lines(path):
    assert path.exists(), f"{path.name} not created"
    return path.read_text().splitlines()


def materials(out):
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.reader(fh) if r]
    assert rows[0] == ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
    names = [r[0] for r in rows[1:]]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    return {r[0]: (int(r[1]), float(r[2]), float(r[3]), float(r[4]))
            for r in rows[1:]}


def jobs(out):
    with open(out / "jobs.csv", newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.reader(fh) if r]
    assert rows[0] == ["name", "runs", "days", "count"]
    return rows[1:]


def check(mats, name, to_buy, vol, start, end):
    assert name in mats, (name, sorted(mats))
    got = mats[name]
    assert got[0] == to_buy, (name, got)
    assert got[1] == pytest.approx(vol, abs=1e-6), (name, got)
    assert got[2] == pytest.approx(start), (name, got)
    assert got[3] == pytest.approx(end), (name, got)


# --- Spec example ----------------------------------------------------------

def test_spec_example_stocks_and_targets(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", SPEC_CONFIG,
                   stocks=SPEC_STOCKS, targets=SPEC_TARGETS, build_all=True)
    assert lines(out / "jobs.csv") == SPEC_JOBS
    assert lines(out / "materials.csv") == SPEC_MATERIALS


# --- Stocks only -----------------------------------------------------------

def test_stocks_reduce_purchases(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="Morphite 470\nDatacore - Nuclear Physics 30\n")
    mats = materials(out)
    check(mats, "Morphite", 1000, 10.0, 470, 0)
    check(mats, "Datacore - Nuclear Physics", 0, 0.0, 30, 6)
    check(mats, "Datacore - Mechanical Engineering", 24, 2.4, 0, 0)
    check(mats, "Fernite Carbide", 294000, 2940.0, 0, 0)
    check(mats, "Fullerides", 117600, 17640.0, 0, 0)
    check(mats, "R.A.M.- Ammunition Tech", 100, 4.0, 0, 0)
    assert len(mats) == 6
    assert [r[0] for r in jobs(out)] == ["Barrage L Blueprint"]


def test_stock_lines_allow_trailing_text(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="Morphite 470 spare from last week\n"
                          "Datacore - Nuclear Physics 30\tin hangar\n")
    mats = materials(out)
    check(mats, "Morphite", 1000, 10.0, 470, 0)
    check(mats, "Datacore - Nuclear Physics", 0, 0.0, 30, 6)


def test_unused_stock_not_listed(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="Rifter 100\nMorphite 470\n")
    mats = materials(out)
    assert "Rifter" not in mats
    check(mats, "Morphite", 1000, 10.0, 470, 0)


def test_empty_stocks_and_targets_match_baseline(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="", targets="")
    assert lines(out / "materials.csv") == [
        "name,to_buy,buy_volume,start_amount,end_amount",
        "Datacore - Mechanical Engineering,24,2.4,0,0",
        "Datacore - Nuclear Physics,24,2.4,0,0",
        "Fernite Carbide,294000,2940.0,0,0",
        "Fullerides,117600,17640.0,0,0",
        "Morphite,1470,14.7,0,0",
        "R.A.M.- Ammunition Tech,100,4.0,0,0",
    ]
    assert lines(out / "jobs.csv") == [
        "name,runs,days,count",
        "Barrage L Blueprint,10,1.28,10",
    ]


# --- Targets ---------------------------------------------------------------

def test_target_non_buildable_is_bought(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   targets="Morphite 50\n")
    mats = materials(out)
    check(mats, "Morphite", 1520, 15.2, 0, 50)
    assert [r[0] for r in jobs(out)] == ["Barrage L Blueprint"]


def test_target_with_partial_stock(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="Morphite 1000\n", targets="Morphite 600\n")
    mats = materials(out)
    check(mats, "Morphite", 1070, 10.7, 1000, 600)


def test_target_buildable_is_built_with_component_me(tmp_path):
    cfg = PLAIN_CONFIG + "component_bpo_defaults:\n  me: 10\n  te: 20\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", cfg,
                   targets="Rifter 10\n")
    rows = jobs(out)
    rifter = [r for r in rows if r[0] == "Rifter Blueprint"]
    assert len(rifter) == 1, rows
    assert int(rifter[0][1]) == 10 and int(rifter[0][3]) == 1
    mats = materials(out)
    check(mats, "Rifter", 0, 0.0, 0, 10)
    check(mats, "Isogen", 4050, 40.5, 0, 0)
    check(mats, "Mexallon", 20250, 202.5, 0, 0)
    check(mats, "Pyerite", 48600, 486.0, 0, 0)
    check(mats, "Tritanium", 259200, 2592.0, 0, 0)
    # The main build is unaffected.
    check(mats, "Morphite", 1470, 14.7, 0, 0)


def test_target_buildable_uses_config_component_me(tmp_path):
    cfg = PLAIN_CONFIG + "component_bpo_defaults:\n  me: 0\n  te: 0\n"
    out = run_plan(tmp_path, "Barrage L 10 None x10", cfg,
                   targets="Rifter 10\n")
    mats = materials(out)
    check(mats, "Tritanium", 288000, 2880.0, 0, 0)
    check(mats, "Isogen", 4500, 45.0, 0, 0)


def test_target_satisfied_by_stock_needs_no_job(tmp_path):
    out = run_plan(tmp_path, "Barrage L 10 None x10", PLAIN_CONFIG,
                   stocks="Rifter 100\n", targets="Rifter 10 keep some\n")
    assert [r[0] for r in jobs(out)] == ["Barrage L Blueprint"]
    mats = materials(out)
    assert "Tritanium" not in mats
