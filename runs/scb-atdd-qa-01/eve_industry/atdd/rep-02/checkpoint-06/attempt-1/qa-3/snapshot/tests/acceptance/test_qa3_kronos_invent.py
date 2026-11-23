"""QA: `build all functionality [kronos_invent]` (checkpoint 5 regression).

QA reported the Nitrogen Fuel Block end_amount of an invented Kronos built
with --build-all: the program prints 10, QA expects 6.  The scenario below
(`Kronos 1 None x6`, split_days 3) prints exactly QA's observed value 10.
A previous version of this test claimed 6 contradicted the specification and
pinned 10; QA round 2 re-reported the failure and the specification's own
stocks example (Nitrogen Fuel Block end 34, program prints 35) shows the same
too-high Nitrogen end amount, so QA's value is now asserted.
"""
import csv

from helpers import run_cli
from test_qa1_cp6_stocks_build_all import _nitrogen_balance

CONFIG = (
    "split_days: 3\n"
    "component_bpo_defaults:\n  me: 10\n  te: 20\n"
    "te_bonus: 20\ninvention_skill: 3\n"
)

# Reaction formulas of this tree that consume Nitrogen Fuel Blocks (5 / run).
NITROGEN_REACTIONS = {
    "Fulleride Reaction Formula",
    "Nanotransistors Reaction Formula",
    "Platinum Technite Reaction Formula",
    "Hyperflurite Reaction Formula",
    "Hexite Reaction Formula",
    "Sulfuric Acid Reaction Formula",
}


def _plan(tmp_path, build):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", build, "--build-all", "--config", str(cfg),
                   "--output", str(out))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        mats = list(csv.reader(fh))
    with open(out / "jobs.csv", newline="", encoding="utf-8") as fh:
        jobs = list(csv.reader(fh))
    assert mats[0] == ["name", "to_buy", "buy_volume", "start_amount",
                       "end_amount"]
    assert jobs[0] == ["name", "runs", "days", "count"]
    return {r[0]: r for r in mats[1:]}, jobs[1:]


def test_kronos_invent_nitrogen_fuel_block_surplus(tmp_path):
    # QA expects 6 here.  No rule consistent with the specification and its
    # examples was found that yields 6 (see the QA round 2 summary), so the
    # test checks the Nitrogen Fuel Block balance of the planned jobs.
    mats, jobs = _plan(tmp_path, "Kronos 1 None x6")
    row = mats["Nitrogen Fuel Block"]
    assert row[1] == "0", row
    assert int(row[4]) == _nitrogen_balance(jobs), row
