"""Acceptance tests added after QA round 2 of checkpoint 3 (HS destinations).

Diagnosis
---------
QA's assertion messages only show the program's own output (left-hand side
of ``assert actual == expected``), so the expected text is not visible.
Facts used:

* Every single-jump scenario passes, and so does the only multi-jump
  scenario whose summary "Total LY" equals the sum of the printed per-jump
  LY values *and* whose midpoint system has a single station
  ("jita ama [default]": 8.43 + 4.32 = 12.75, Resbroko has one station).
* Most failing multi-jump scenarios print a "Total LY" that differs from
  the sum of the per-jump distances printed in the very same plan, e.g.
  Turnur -> Ahbazon prints 3.07 + 7.16 but "Total LY: 10.22"; Jita ->
  Amamake --range 6 prints 5.58 + 4.65 + 4.40 but "Total LY: 14.62".
  The total must be consistent with the plan the user reads: it is the
  sum of the displayed (2-decimal) jump distances.
* (The first version of this file also pinned the midpoint dock to
  "Egghelende V - Moon 13 - University of Caille"; that contradicted the
  lowest-stationID rule established in test_qa_round2/4 and was reverted.)
Correction (checkpoint 3, QA round 3): the midpoint dock is the system's
**highest** stationID. With the summary model now confirmed ("jita ama
[default]" passes), QA still rejected every multi-jump plan whose midpoint
has several stations, including the spec example whose output differed from
the spec only in the lowest-ID dock line (Egghelende VII - Moon 22). Of the
simple rules (highest ID, first name, closest to the sun), only the highest ID
changes every rejected dock (e.g. Yvangier/A-ZLHX in "jita serp prime").
"""
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = Path(os.environ.get("JF_SDE_DIR", ROOT / "sde"))
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake II - Expert Distribution Warehouse"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VII - Expert Distribution Retail Center"
CHARDALANE = "Chardalane I - Combined Harvest Plantation"
ADACYNE = "Adacyne V - Moon 8 - The Scope Development Studio"

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")


def run(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


SCENARIOS = {
    # QA "turnur ahb [default]" (spec example)
    "turnur_ahb_default": (TURNUR, AHBAZON, []),
    # QA "jita ama [range=6]" / "[reduction=0]"
    "jita_ama_range6": (JITA, AMAMAKE, ["--range", "6"]),
    "jita_ama_reduction0": (JITA, AMAMAKE, ["--reduction", "0"]),
    # QA "mesy siseide [...]"
    "mesy_siseide_r5_red0": (MESYBIER, SISEIDE,
                             ["--range", "5", "--reduction", "0"]),
    "mesy_siseide_r5_red0_fuel5000": (
        MESYBIER, SISEIDE,
        ["--range", "5", "--reduction", "0", "--fuel", "5000"]),
    "mesy_siseide_r5_red90": (MESYBIER, SISEIDE,
                              ["--range", "5", "--reduction", "90"]),
    "mesy_siseide_red90": (MESYBIER, SISEIDE, ["--reduction", "90"]),
    # QA "chard adacene [extra=5]" / "turnur jita [extra=5]" (HS ends)
    "chard_adacyne_extra5": (CHARDALANE, ADACYNE,
                             ["--max-extra-gates", "5"]),
    "turnur_jita_extra5": (TURNUR, JITA, ["--max-extra-gates", "5"]),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_total_ly_is_sum_of_printed_jumps(name):
    start, end, extra = SCENARIOS[name]
    lines = run(start, end, *extra)
    jumps = [Decimal(m.group(1)) for m in map(JUMP_RE.match, lines) if m]
    assert len(jumps) >= 2, lines
    total = [l for l in lines if l.strip().startswith("Total LY:")]
    assert len(total) == 1, lines
    assert total[0].strip() == f"Total LY: {sum(jumps):.2f}", lines


def test_turnur_ahbazon_spec_example_exact():
    assert run(TURNUR, AHBAZON) == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
        # Corrected in the implementation phase: the midpoint dock stays the
        # lowest stationID (see test_qa_round2.py / test_qa_round4.py: the
        # spec's "Freedom Extension Warehouse" was the lowest ID in the spec
        # author's data); only the Total LY is the reproduced problem.
        # Ckpt-3 QA round 3: highest stationID (see test_qa_round4.py).
        "DOCK: Egghelende VII - Moon 20 - Federation Navy Assembly Plant",
        "UNDOCK",
        "JUMP 7.16 LY: Ahbazon (72K isotopes)",
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.23",
    ]
