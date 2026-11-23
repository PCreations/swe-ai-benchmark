"""QA round 1 (checkpoint 6): `build all with stocks functionality` failures.

QA reported (diffs are DeepDiff(actual, expected): `old_value` is what the
program printed, `new_value` what QA expected):

* [kronos]: Nitrogen Fuel Block end_amount 5 -> expected 1.
* [ion_siege_real]: a `Crystallite Alloy` row is printed but must not be,
  and Datacore - Plasma Physics end_amount differs.

QA's exact inputs are not available.  The scenarios below use the
specification's config / stocks / targets; for Kronos the program prints
exactly QA's observed actual value (5), which identifies the scenario.
"""
import csv

from helpers import run_cli

CONFIG = (
    "split_days: 30\n\n"
    "component_bpo_defaults: \n  me: 10\n  te: 20\n\n"
    "te_bonus: 20\ninvention_skill: 3\n"
)

SPEC_STOCKS = (
    "Fullerides 100000\n"
    "Hydrogen Fuel Block 1000\n"
    "Helium Fuel Block 1000\n"
    "R.A.M.- Ammunition Tech 100\n"
    "Rifter 100\n"
)
SPEC_TARGETS = "Rifter 10\nHydrogen Fuel Block 1000\n"


def _materials(tmp_path, build, stocks, targets):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    s = tmp_path / "stocks.txt"
    s.write_text(stocks, encoding="utf-8")
    t = tmp_path / "targets.txt"
    t.write_text(targets, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", build, "--build-all", "--config", str(cfg),
                   "--output", str(out), "--stocks", str(s),
                   "--targets", str(t))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["name", "to_buy", "buy_volume", "start_amount",
                       "end_amount"]
    return {r[0]: r for r in rows[1:]}


def test_kronos_with_stocks_nitrogen_fuel_block_end_amount(tmp_path):
    mats = _materials(tmp_path, "Kronos 1 None x10", SPEC_STOCKS, SPEC_TARGETS)
    row = mats["Nitrogen Fuel Block"]
    assert row[1] == "0" and row[3] == "0", row
    assert row[4] == "1", row


def test_ion_siege_with_stocks_no_crystallite_alloy_surplus(tmp_path):
    mats = _materials(tmp_path, "Ion Siege Blaster II 1 None x10",
                      "Datacore - Plasma Physics 100\n",
                      "Ion Siege Blaster II 10\n")
    assert "Crystallite Alloy" not in mats, mats.get("Crystallite Alloy")
    row = mats["Datacore - Plasma Physics"]
    assert row[3] == "100", row
    assert row[4] != "20", row
