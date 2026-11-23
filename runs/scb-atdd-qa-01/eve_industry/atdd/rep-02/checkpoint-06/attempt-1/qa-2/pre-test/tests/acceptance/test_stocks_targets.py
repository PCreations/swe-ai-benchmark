"""Acceptance tests for `python industry.py plan ... --stocks FILE --targets FILE`."""
import csv

from helpers import run_cli

MATERIALS_HEADER = "name,to_buy,buy_volume,start_amount,end_amount"
JOBS_HEADER = "name,runs,days,count"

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

SPEC_JOBS = [
    JOBS_HEADER,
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

SPEC_MATERIALS = [
    MATERIALS_HEADER,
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
    # The spec example prints 34 here, but its own jobs (Nitrogen Fuel Block
    # Blueprint x2 -> 80 blocks; Fulleride 6 runs + Platinum Technite 3 runs
    # at 5 blocks/run -> 45 consumed) give 80 - 45 = 35.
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


def _plan(tmp_path, build, stocks=None, targets=None, build_all=True,
          config=CONFIG):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = tmp_path / "build.yaml"
    cfg.write_text(config, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    args = ["plan", build]
    if build_all:
        args.append("--build-all")
    args += ["--config", str(cfg), "--output", str(out)]
    if stocks is not None:
        p = tmp_path / "stocks.txt"
        p.write_text(stocks, encoding="utf-8")
        args += ["--stocks", str(p)]
    if targets is not None:
        p = tmp_path / "targets.txt"
        p.write_text(targets, encoding="utf-8")
        args += ["--targets", str(p)]
    proc = run_cli(*args)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return out


def _read_raw(path):
    text = path.read_text(encoding="utf-8")
    return [ln.rstrip("\r") for ln in text.strip("\n").split("\n")]


def _materials(out):
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert ",".join(rows[0]) == MATERIALS_HEADER
    return {r[0]: r for r in rows[1:]}


def _jobs(out):
    with open(out / "jobs.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert ",".join(rows[0]) == JOBS_HEADER
    return rows[1:]


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

def test_spec_example_stocks_and_targets(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10", SPEC_STOCKS, SPEC_TARGETS)
    assert _read_raw(out / "jobs.csv") == SPEC_JOBS
    assert _read_raw(out / "materials.csv") == SPEC_MATERIALS


def test_stock_lines_allow_trailing_content(tmp_path):
    stocks = (
        "Fullerides 100000 some trailing comment\n"
        "Hydrogen Fuel Block 1000\textra\tcolumns 42\n"
        "Helium Fuel Block 1000   # note\n"
        "R.A.M.- Ammunition Tech 100 x y z\n"
        "Rifter 100 anything goes here\n"
    )
    targets = (
        "Rifter 10 keep ten around\n"
        "Hydrogen Fuel Block 1000 fuel reserve\n"
    )
    out = _plan(tmp_path, "Barrage L 10 None x10", stocks, targets)
    assert _read_raw(out / "jobs.csv") == SPEC_JOBS
    assert _read_raw(out / "materials.csv") == SPEC_MATERIALS


# ---------------------------------------------------------------------------
# Stocks only
# ---------------------------------------------------------------------------

def test_stocks_only_cover_buy_material_without_build_all(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10",
                stocks="R.A.M.- Ammunition Tech 40\nMorphite 2000\n",
                build_all=False)
    assert _read_raw(out / "jobs.csv") == [
        JOBS_HEADER,
        "Barrage L Blueprint,10,1.28,10",
    ]
    mats = _materials(out)
    # Partially covered: buy the rest, stock fully consumed.
    assert mats["R.A.M.- Ammunition Tech"] == [
        "R.A.M.- Ammunition Tech", "60", "2.4", "40", "0"]
    # Fully covered: nothing bought, leftover stock remains.
    assert mats["Morphite"] == ["Morphite", "0", "0.0", "2000", "530"]
    # Untouched rows keep their previous values.
    assert mats["Fernite Carbide"] == [
        "Fernite Carbide", "294000", "2940.0", "0", "0"]
    assert mats["Fullerides"] == ["Fullerides", "117600", "17640.0", "0", "0"]


def test_stocked_component_is_not_built(tmp_path):
    # Enough R.A.M. on hand: no R.A.M. job, no R.A.M. inputs needed.
    base = _materials(_plan(tmp_path / "a", "Barrage L 10 None x10"))
    out = _plan(tmp_path / "b", "Barrage L 10 None x10",
                stocks="R.A.M.- Ammunition Tech 100\n")
    names = [r[0] for r in _jobs(out)]
    assert "R.A.M.- Ammunition Tech Blueprint" not in names
    mats = _materials(out)
    assert mats["R.A.M.- Ammunition Tech"] == [
        "R.A.M.- Ammunition Tech", "0", "0.0", "100", "0"]
    # R.A.M. inputs (minerals) are no longer bought.
    for mineral in ("Tritanium", "Pyerite", "Mexallon", "Isogen", "Nocxium"):
        if mineral in mats:
            assert int(mats[mineral][1]) < int(base[mineral][1]), mineral


# ---------------------------------------------------------------------------
# Targets only
# ---------------------------------------------------------------------------

def test_target_buildable_item_is_built(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10", targets="Rifter 10\n")
    jobs = _jobs(out)
    rifter_runs = sum(int(r[1]) * int(r[3]) for r in jobs
                      if r[0] == "Rifter Blueprint")
    assert rifter_runs == 10
    mats = _materials(out)
    assert mats["Rifter"] == ["Rifter", "0", "0.0", "0", "10"]


def test_target_satisfied_by_stock_builds_nothing(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10",
                stocks="Rifter 100\n", targets="Rifter 10\n")
    names = [r[0] for r in _jobs(out)]
    assert "Rifter Blueprint" not in names
    mats = _materials(out)
    if "Rifter" in mats:
        assert mats["Rifter"][1] == "0"
        assert mats["Rifter"][4] == "100"


def test_target_non_buildable_item_is_bought(tmp_path):
    base = _materials(_plan(tmp_path / "a", "Barrage L 10 None x10"))
    out = _plan(tmp_path / "b", "Barrage L 10 None x10",
                targets="Morphite 500\n")
    mats = _materials(out)
    assert int(mats["Morphite"][1]) == int(base["Morphite"][1]) + 500
    assert mats["Morphite"][3] == "0"
    assert mats["Morphite"][4] == "500"
    # Jobs unchanged: Morphite is never built.
    assert _read_raw(out / "jobs.csv") == _read_raw(tmp_path / "a" / "out" / "jobs.csv")


def test_target_partially_stocked_raw_material_buys_difference(tmp_path):
    out = _plan(tmp_path, "Barrage L 10 None x10", build_all=False,
                stocks="Morphite 2000\n", targets="Morphite 1000\n")
    mats = _materials(out)
    # Need 1470 for the build + keep 1000; have 2000 -> buy 470.
    assert mats["Morphite"] == ["Morphite", "470", "4.7", "2000", "1000"]


def test_target_inventable_item_is_built_via_invention(tmp_path):
    base = _materials(_plan(tmp_path / "a", "Barrage L 10 None x10"))
    # The target is a different inventable item than the one being built:
    # the main job's own output (500000 Barrage L) counts toward a target on
    # Barrage L itself, so it would not trigger any extra invention.
    out = _plan(tmp_path / "b", "Barrage L 10 None x10",
                targets="Barrage M 5000\n")
    mats = _materials(out)
    row = mats["Barrage M"]
    assert row[1] == "0"
    assert int(row[4]) >= 5000
    # Extra invention needs more datacores than the base plan.
    for dc in ("Datacore - Mechanical Engineering", "Datacore - Nuclear Physics"):
        assert int(mats[dc][1]) > int(base[dc][1]), dc
    base_runs = sum(int(r[1]) * int(r[3])
                    for r in _jobs(tmp_path / "a" / "out")
                    if r[0] == "Barrage L Blueprint")
    runs = sum(int(r[1]) * int(r[3]) for r in _jobs(out)
               if r[0] == "Barrage L Blueprint")
    assert runs == base_runs
    assert any(r[0] == "Barrage M Blueprint" for r in _jobs(out))
