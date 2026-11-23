"""Acceptance tests added after QA round 2 of checkpoint 2 (cloak).

Only the public CLI is used: ``python did_he_say_jump.py ...`` with the SDE
shipped in ``<repo>/sde``.

Diagnosis
---------
QA still rejects every multi-jump scenario (3 cloak, 10 checkpoint-1
regressions) and accepts every single-jump one. The current program
computes the cooldown after the 2nd+ jump as (new fatigue) / 10, which
prints "End Cooldown: 00:03" for the specification's own Turnur -> Ahbazon
example, whereas the specification prints 00:02. That was the wrong
correction made in earlier rounds.

The cooldown rule that reproduces the spec example (and is the game's jump
activation rule) is

    t_c = max(t_f_before_jump / 10, 1 + effective distance)

where t_f_before_jump is the fatigue left after waiting out the previous
cooldown; fatigue itself is unchanged:
t_f <- max(t_f, 10) * (1 + effective distance), capped at 5 h, t_c <= 30 min.
Spec example: 13.07 - 1.307 = 11.763 -> max(1.18, 1.716) = 1.716 -> 00:02,
fatigue 11.763 * 1.716 = 20.19 -> 00:21.

Midpoint docks stay at the lowest stationID (test_qa_round4.py).
Correction (checkpoint 2, QA round 3): QA kept rejecting every multi-jump
summary produced with fatigue decay while waiting. The fatigue model is now
the literal spec formula without decay (t_c = new t_f / 10); simulations and
pinned values were updated (see test_qa_round6.py).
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


def simulate(dists, reduction):
    """Fatigue model with t_c = max(pre-jump fatigue / 10, 1 + eff)."""
    f = c = wait = 0.0
    # Corrected in checkpoint 2 QA round 3 (see test_qa_round6.py): literal
    # spec formula, no fatigue decay while waiting, t_c = new t_f / 10.
    for i, d in enumerate(dists):
        eff = d * (100 - reduction) / 100.0
        if i == 0:
            f = 10.0 * (1.0 + eff)
            c = 1.0 + eff
        else:
            # Corrected in checkpoint 3 QA round 1 (test_qa_round7.py):
            # fatigue decays while waiting, t_c = max(pre / 10, 1 + eff).
            wait += c
            pre = max(f - c, 0.0)
            f = min(max(pre, 10.0) * (1.0 + eff), 300.0)
            c = max(pre / 10.0, 1.0 + eff)
        c = min(c, 30.0)
    return wait, f, c


def test_spec_example_end_cooldown_is_two_minutes():
    _, summ = parse(run(TURNUR, AHBAZON))
    assert summ == {
        "End Cooldown": "00:02",
        "End Fatigue": "00:21",
        "Isotopes Used": "103K",
        "Time Waiting": "00:02",
        "Total LY": "10.22",
    }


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
def test_end_cooldown_follows_activation_rule(name):
    start, end, extra, reduction = SCENARIOS[name]
    jumps, summ = parse(run(start, end, *extra))
    lo = simulate([d - 0.005 for d in jumps], reduction)
    hi = simulate([d + 0.005 for d in jumps], reduction)
    got = (minutes(summ["Time Waiting"]), minutes(summ["End Fatigue"]),
           minutes(summ["End Cooldown"]))
    for i in range(3):
        assert ceil_min(lo[i]) <= got[i] <= ceil_min(hi[i]), (jumps, summ, lo, hi)
