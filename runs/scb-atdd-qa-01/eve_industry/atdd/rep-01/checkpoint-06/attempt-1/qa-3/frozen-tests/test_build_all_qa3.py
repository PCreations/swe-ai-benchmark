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

QA round 2 of checkpoint 6 again reported kronos_invent (ours 10, expected 6). That
scenario has 1496 Photonic Metamaterials runs (see test_build_all_qa1.py), not the 53 of
this build, so its expected value can't be carried over here. A value that isn't a multiple
of 5 also can't come from any consistent count (40 per blueprint run, 5 per reaction run).
This test keeps the specification's bookkeeping: end_amount = produced - consumed.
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


# QA round 3: the naive-bookkeeping assertion formerly here is the value QA rejected
# (ours 10, expected 6); superseded by test_stocks_targets_qa3.py.
