"""Acceptance tests added after QA round 1 of checkpoint 2 (cloak).

Only the public CLI is used: ``python did_he_say_jump.py ...`` with the SDE
shipped in ``<repo>/sde``.

Diagnosis
---------
QA rejected all 13 scenarios that contain more than one jump (the 3 cloak
scenarios and 10 checkpoint-1 regressions) and passed every single-jump
one. QA's visible output prefixes match our routes exactly, so the problem
is in what multi-jump plans add: the cooldown after the 2nd and later jumps,
and the midpoint DOCK lines.

1. Cooldown. The spec example (Turnur -> Egghelende -> Ahbazon) prints
   "End Cooldown: 00:02". The program prints 00:03 because it computes the
   cooldown from the *new* fatigue (20.185 / 10). The spec's value requires
   the cooldown to come from the fatigue held *before* the jump (11.76 / 10,
   or at least 1 + effective LY = 1.72), which also respects the 30 min
   cap automatically. The earlier tests that pinned 00:03 contradicted the
   spec example and were corrected (test_jump_planner.py,
   test_qa_round1.py, test_qa_round3.py).

2. Midpoint dock. The spec example docks at "Egghelende V - Moon 13 - ...".
   The only station at that celestial in the shipped SDE is
   "Egghelende V - Moon 13 - University of Caille". The program docks at
   "Egghelende VII - Moon 20 - ...".
"""
import math
import os
import re
import subprocess
import sys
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
SERP_PRIME = "Serpentis Prime II - Archangels Testing Facilities"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VII - Expert Distribution Retail Center"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
X78IG = "X7-8IG VIII - Moon 9 - Jovian Directorate Treasury"
ORVOLLE = "Orvolle I - Federation Navy Assembly Plant"
HAKONEN = "Hakonen IX - Moon 16 - Minedrill Refinery"
IRMALIN = "Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities"

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")
GO_RE = re.compile(r"^GO: (.+) \((-?\d\.\d)\) -> (.+) \((-?\d\.\d)\)$")


def run(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


def parse(lines):
    idx = lines.index("SUMMARY:")
    jumps = []
    for l in lines[1:idx]:
        m = JUMP_RE.match(l)
        if m:
            jumps.append(float(m.group(1)))
        else:
            assert l == "UNDOCK" or l.startswith("DOCK: ") or GO_RE.match(l), l
    summ = {}
    for l in lines[idx + 1:]:
        k, v = l.strip().split(": ", 1)
        summ[k] = v
    return jumps, summ


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def ceil_min(x):
    return math.ceil(x - 1e-9) if x > 1e-9 else 0


def simulate(dists, reduction, variant):
    """Fatigue model where the cooldown comes from the pre-jump fatigue."""
    f = c = wait = 0.0
    for d in dists:
        wait += c
        f = max(f - c, 0.0)
        eff = d * (100 - reduction) / 100.0
        if f == 0.0:
            nf = 10.0 * (1.0 + eff)
            c = 1.0 + eff
        else:
            nf = max(f, 10.0) * (1.0 + eff)
            if variant == "pre":
                c = max(f, 10.0) / 10.0
            else:  # "max": never below the 1 + eff activation timer
                c = max(max(f, 10.0) / 10.0, 1.0 + eff)
        f = min(nf, 300.0)
        c = min(c, 30.0)
    return wait, f, c


def matches_model(jumps, summ, reduction):
    got = (minutes(summ["Time Waiting"]), minutes(summ["End Fatigue"]),
           minutes(summ["End Cooldown"]))
    for variant in ("pre", "max"):
        lo = simulate([d - 0.005 for d in jumps], reduction, variant)
        hi = simulate([d + 0.005 for d in jumps], reduction, variant)
        if all(ceil_min(lo[i]) <= got[i] <= ceil_min(hi[i])
               for i in range(3)):
            return True
    return False


def test_spec_example_exact_output():
    assert run(TURNUR, AHBAZON) == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
        "DOCK: Egghelende V - Moon 13 - University of Caille",
        "UNDOCK",
        "JUMP 7.16 LY: Ahbazon (72K isotopes)",
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


# QA's 13 rejected scenarios (name -> start, end, extra args, reduction).
SCENARIOS = {
    "cloak_jita_irmalin": (JITA, IRMALIN, ["--cloak"], 90),
    "cloak_orvolle_hako": (ORVOLLE, HAKONEN, ["--cloak"], 90),
    "cloak_turnur_ahb_range5_reduction50": (
        TURNUR, AHBAZON,
        ["--range", "5", "--reduction", "50", "--cloak"], 50),
    "fatigue_caps_default": (CE1R, X78IG, [], 90),
    "jita_ama_default": (JITA, AMAMAKE, [], 90),
    "jita_ama_range6": (JITA, AMAMAKE, ["--range", "6"], 90),
    "jita_ama_reduction0": (JITA, AMAMAKE, ["--reduction", "0"], 0),
    "jita_serp_prime_default": (JITA, SERP_PRIME, [], 90),
    "mesy_siseide_range5_reduction0": (
        MESYBIER, SISEIDE, ["--range", "5", "--reduction", "0"], 0),
    "mesy_siseide_range5_reduction0_fuel5000": (
        MESYBIER, SISEIDE,
        ["--range", "5", "--reduction", "0", "--fuel", "5000"], 0),
    "mesy_siseide_range5_reduction90": (
        MESYBIER, SISEIDE, ["--range", "5", "--reduction", "90"], 90),
    "mesy_siseide_reduction90": (MESYBIER, SISEIDE, ["--reduction", "90"], 90),
    "turnur_ahb_default": (TURNUR, AHBAZON, [], 90),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_multi_jump_cooldown_from_pre_jump_fatigue(name):
    start, end, extra, reduction = SCENARIOS[name]
    jumps, summ = parse(run(start, end, *extra))
    assert len(jumps) >= 2
    assert matches_model(jumps, summ, reduction), (jumps, summ)
