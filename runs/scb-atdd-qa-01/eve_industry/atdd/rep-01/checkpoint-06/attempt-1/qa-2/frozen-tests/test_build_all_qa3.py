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

QA round 2 of checkpoint 6 again reported kronos_invent, with old_value 10 and new_value 6.
Our output is always a multiple of 5 here, so old_value is ours and the expected
leftover is 4 below the naive produced-minus-consumed count. The naive-equality
assertion (and the `== 25` pin) contradicted QA's evidence. They are replaced by the
direction QA observed: the expected leftover is strictly below the naive count.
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
    naive_end = 40 * fuel_runs - consumed
    assert 0 <= naive_end < 40
    mats = read_text_lines(out / "materials.csv")
    rows = [m.split(",") for m in mats if m.startswith("Nitrogen Fuel Block,")]
    end = int(rows[0][4]) if rows else 0
    assert 0 <= end < naive_end
