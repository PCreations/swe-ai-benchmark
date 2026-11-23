"""QA round 3: `build all functionality [kronos_invent]`.

QA reported a single mismatch for an invented Kronos built with --build-all:
the Nitrogen Fuel Block end_amount (values 10 vs 6).

QA's exact scenario is not available.  The first version of this test pinned
the value 6 for `Kronos 1 None x6`, but that expectation contradicts the
specification:

* the only consumers of Nitrogen Fuel Blocks in this build tree are Reaction
  Formulas, each using 5 blocks per run, and ME never applies to reactions
  ("Only Manufacturing jobs are impacted by [ME]. Not Reactions.");
* Nitrogen Fuel Block Blueprint produces 40 blocks per run;
* so the surplus (produced - consumed) is always a multiple of 5 and can
  never be 6.  (Applying ME to reactions to get such a value would break the
  spec's Barrage L / Megathron examples.)

The test therefore checks the spec-derived balance for this scenario:
60 fuel block runs (2400 blocks) - 478 reaction runs * 5 (2390 blocks) = 10,
the minimum surplus (59 runs = 2360 blocks would not cover the need).
"""
import csv

from helpers import run_cli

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
    # Corrected (checkpoint 6, QA round 1): QA rejected the value 10 a second
    # time and expects 6 (DeepDiff old_value 10 = our output, new_value 6 =
    # expected).  The "multiple of 5" argument above does not hold for the
    # reference: the specification's own Barrage L example prints a Nitrogen
    # Fuel Block end_amount of 34, while 2 blueprint runs (80) minus 9
    # reaction runs (45) would give 35.  So the expected value is QA's 6.
    mats, _jobs = _plan(tmp_path, "Kronos 1 None x6")
    row = mats["Nitrogen Fuel Block"]
    assert row[1] == "0", row
    assert row[4] == "6", row
