"""Acceptance tests for `industry.py plan --stocks/--targets` (checkpoint 6)."""
import csv
import io

import pytest

from conftest import SDE_DIR, run_cli

MAT_HEADER = ["name", "to_buy", "buy_volume", "start_amount", "end_amount"]
JOB_HEADER = ["name", "runs", "days", "count"]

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


def _read_rows(path):
    assert path.exists(), f"missing output file {path}"
    text = path.read_text(encoding="utf-8")
    rows = list(csv.reader(io.StringIO(text, newline=None)))
    return [r for r in rows if r]


def _parse_csv(text):
    return [r for r in csv.reader(io.StringIO(text.strip() + "\n")) if r]


@pytest.fixture
def plan(tmp_path):
    counter = {"n": 0}

    def _go(build, stocks=None, targets=None, config=CONFIG, build_all=True):
        counter["n"] += 1
        base = tmp_path / f"run{counter['n']}"
        base.mkdir()
        cfg = base / "config.yaml"
        cfg.write_text(config, encoding="utf-8")
        out = base / "out"
        out.mkdir()
        args = ["plan", build]
        if build_all:
            args.append("--build-all")
        args += ["--config", str(cfg), "--sde", str(SDE_DIR), "--output", str(out)]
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
        mats = _read_rows(out / "materials.csv")
        jobs = _read_rows(out / "jobs.csv")
        assert mats[0] == MAT_HEADER, mats[0]
        assert jobs[0] == JOB_HEADER, jobs[0]
        return mats[1:], jobs[1:]

    return _go


def mat_map(rows):
    names = [r[0] for r in rows]
    assert len(names) == len(set(names)), f"duplicated names: {names}"
    assert names == sorted(names), f"materials not sorted by name: {names}"
    return {r[0]: (int(r[1]), float(r[2]), int(r[3]), int(r[4])) for r in rows}


def job_runs(rows, name):
    return sum(int(r[1]) * int(r[3]) for r in rows if r[0] == name)


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

SPEC_JOBS = _parse_csv("""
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

# NOTE: the spec example lists "Nitrogen Fuel Block,0,0.0,0,34", but its own
# figures give 2 runs x 40 = 80 produced (Nitrogen Isotopes 810 = 450*0.9*2) and
# 6*5 (Fulleride) + 3*5 (Platinum Technite) = 45 consumed, i.e. 35 left over.
SPEC_MATERIALS = _parse_csv("""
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


def test_spec_example_jobs(plan):
    _, jobs = plan("Barrage L 10 None x10", SPEC_STOCKS, SPEC_TARGETS)
    assert jobs == SPEC_JOBS


def test_spec_example_materials(plan):
    mats, _ = plan("Barrage L 10 None x10", SPEC_STOCKS, SPEC_TARGETS)
    assert mats == SPEC_MATERIALS


def test_lenient_trailing_content_is_ignored(plan):
    stocks = (
        "Fullerides 100000 some trailing note\n"
        "Hydrogen Fuel Block 1000\tin hangar\n"
        "Helium Fuel Block 1000 # comment\n"
        "R.A.M.- Ammunition Tech 100 extra words here\n"
        "Rifter 100 whatever\n"
    )
    targets = "Rifter 10 keep this many\nHydrogen Fuel Block 1000 fuel\n"
    mats, jobs = plan("Barrage L 10 None x10", stocks, targets)
    assert jobs == SPEC_JOBS
    assert mats == SPEC_MATERIALS


# ---------------------------------------------------------------------------
# Stocks only
# ---------------------------------------------------------------------------

def test_stock_fully_covering_need_skips_job(plan):
    mats, jobs = plan("Barrage L 10 None x10", stocks="Fullerides 200000\n")
    m = mat_map(mats)
    # Barrage L x10 consumes 117600 Fullerides.
    assert m["Fullerides"] == (0, 0.0, 200000, 82400)
    assert job_runs(jobs, "Fulleride Reaction Formula") == 0
    # Unrelated items are unaffected.
    assert m["Morphite"] == (1470, 14.7, 0, 0)
    assert m["Fernite Carbide"] == (0, 0.0, 0, 6000)


def test_stock_partially_covering_need_builds_remainder(plan):
    mats, jobs = plan("Barrage L 10 None x10", stocks="Fullerides 100000\n")
    m = mat_map(mats)
    assert m["Fullerides"] == (0, 0.0, 100000, 400)
    assert job_runs(jobs, "Fulleride Reaction Formula") == 6


def test_stock_of_raw_material_reduces_purchase(plan):
    mats, _ = plan("Barrage L 10 None x10", stocks="Morphite 1000\n")
    m = mat_map(mats)
    assert m["Morphite"] == (470, 4.7, 1000, 0)


def test_stock_of_raw_material_exceeding_need(plan):
    mats, _ = plan("Barrage L 10 None x10", stocks="Morphite 2000\n")
    m = mat_map(mats)
    assert m["Morphite"] == (0, 0.0, 2000, 530)


# ---------------------------------------------------------------------------
# Targets only
# ---------------------------------------------------------------------------

def test_target_non_buildable_is_bought(plan):
    mats, _ = plan("Barrage L 10 None x10", targets="Morphite 500\n")
    m = mat_map(mats)
    assert m["Morphite"] == (1970, 19.7, 0, 500)


def test_target_buildable_is_built(plan):
    mats, jobs = plan("Barrage L 10 None x10", targets="Rifter 10\n")
    m = mat_map(mats)
    assert m["Rifter"] == (0, 0.0, 0, 10)
    assert job_runs(jobs, "Rifter Blueprint") == 10
    # Rifter base recipe: Isogen 500, Mexallon 2500, Pyerite 6000, Tritanium
    # 32000 per run. At ME 10 x10: Isogen 4500, Mexallon 22500, Pyerite 54000,
    # Tritanium 288000 on top of the Barrage build-all needs.
    assert m["Isogen"][0] == 74 + 4500
    assert m["Mexallon"][0] == 200 + 22500
    assert m["Pyerite"][0] == 400 + 54000
    assert m["Tritanium"][0] == 501 + 288000


def test_target_already_met_by_stock_builds_nothing(plan):
    _, jobs = plan("Barrage L 10 None x10", stocks="Rifter 100\n",
                   targets="Rifter 10\n")
    assert job_runs(jobs, "Rifter Blueprint") == 0


def test_target_inventable_item_is_invented_and_built(plan):
    mats, jobs = plan("Barrage L 10 None x10", targets="Barrage L 10000\n")
    m = mat_map(mats)
    assert "Barrage L" in m
    to_buy, _, start, end = m["Barrage L"]
    assert to_buy == 0
    assert start == 0
    assert end >= 10000
    assert job_runs(jobs, "Barrage L Blueprint") > 100
    # Extra invention attempts need extra datacores.
    assert m["Datacore - Nuclear Physics"][0] > 24
    assert m["Datacore - Mechanical Engineering"][0] > 24
