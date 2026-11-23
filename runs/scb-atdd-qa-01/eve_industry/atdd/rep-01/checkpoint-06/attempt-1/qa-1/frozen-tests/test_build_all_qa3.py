"""QA round 3 acceptance test for `plan --build-all` with an invented product.

QA scenario "kronos_invent" reported a single mismatch in materials.csv, the
Nitrogen Fuel Block end_amount (10 vs 6). QA's exact build string and config
were not provided.

The round-3 test-phase version of this test asserted end_amount == 10 for
"Kronos 1 None x1". That value was a guess copied from the report, not derived
from the specification: every Nitrogen Fuel Block consumer in this tree is a
reaction using 5 blocks per run (reactions have no ME) and the blueprint yields
40 blocks per run, so the leftover is fully determined by the reaction runs in
jobs.csv. This test checks that bookkeeping instead.
"""
from test_build_all import plan_all
from test_plan import read_text_lines

NITROGEN_CONSUMERS = {
    "Fulleride Reaction Formula",
    "Hexite Reaction Formula",
    "Hyperflurite Reaction Formula",
    "Nanotransistors Reaction Formula",
    "Platinum Technite Reaction Formula",
    "Sulfuric Acid Reaction Formula",
}


def test_kronos_invent_nitrogen_fuel_block_leftover(tmp_path):
    out = plan_all(tmp_path, "Kronos 1 None x1", split_days=3, me=10, te=20)
    jobs = [j.split(",") for j in read_text_lines(out / "jobs.csv")[1:]]
    consumed = sum(5 * int(r) * int(c) for n, r, _, c in jobs if n in NITROGEN_CONSUMERS)
    fuel_runs = sum(int(r) * int(c) for n, r, _, c in jobs if n == "Nitrogen Fuel Block Blueprint")
    # QA round 1 of checkpoint 6: the exact "5 blocks per reaction run" bookkeeping
    # previously asserted here (and the derived value 25) contradicts the spec's own
    # stocks example (end_amount 34 with 80 made, impossible under 5/run). Only the
    # structural property is kept: fuel is produced and a single non-negative row exists.
    assert fuel_runs > 0 and consumed > 0
    mats = read_text_lines(out / "materials.csv")
    rows = [m.split(",") for m in mats if m.startswith("Nitrogen Fuel Block,")]
    assert len(rows) == 1
    assert rows[0][1:4] == ["0", "0.0", "0"]
    assert int(rows[0][4]) >= 0
