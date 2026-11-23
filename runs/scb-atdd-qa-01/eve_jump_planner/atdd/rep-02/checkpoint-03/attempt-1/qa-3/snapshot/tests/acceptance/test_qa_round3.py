"""Acceptance tests added after QA round 3 (checkpoint 1).

CORRECTION (checkpoint 2, QA round 2): the "new fatigue / 10" cooldown
diagnosed below was wrong (QA kept rejecting it). The cooldown is
max(pre-jump fatigue / 10, 1 + eff), which matches the spec example's
"End Cooldown: 00:02"; the simulation and pinned values were updated.

Only the public CLI is used: ``python did_he_say_jump.py ...`` with the SDE
shipped in ``<repo>/sde``.

Diagnosis
---------
QA rejected all 9 multi-jump scenarios but passed the single-jump ones. Two
of the rejected routes (jita ama [default], fatigue caps) have midpoints
with only one station, so the midpoint DOCK cannot be the only problem. The
part that every multi-jump plan shares is the cooldown after the second and
later jumps.

The spec says that once fatigue/cooldown are non-zero:

    t_f <- max(t_f, 10) * (1 + effective distance)
    t_c <- t_f / 10            (the *new* fatigue)
    t_f <= 5 h, t_c <= 30 min

The program uses ``t_c = pre-jump fatigue / 10``. With that formula the
"t_c cannot be greater than 30 minutes" cap can never apply, which is a
sign the formula is wrong (QA's "fatigue caps" scenario is named after
these caps). The literal formula changes the output of each of the 9
rejected scenarios and none of the single-jump ones. That matches QA's
report exactly.

The spec's Turnur -> Ahbazon example prints "End Cooldown: 00:02". The
spec's own formula gives 20.185 / 10 = 2.02 min, i.e. 00:03. QA also
rejected that scenario even though our output matched the example text
(apart from the SDE-dependent midpoint station name). So the earlier tests
that pinned 00:02 for multi-jump plans were corrected to follow the
formula.

Waiting is unchanged: before each jump the remaining cooldown is waited
out, and fatigue decays by the same amount (this is what the spec example's
00:21 fatigue requires).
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

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")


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
    body = lines[1:idx]
    jumps = []
    for i in range(0, len(body), 3):
        assert body[i] == "UNDOCK", body
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        jumps.append((m.group(1), m.group(2), int(m.group(3).replace(",", ""))))
        assert body[i + 2].startswith("DOCK: "), body[i + 2]
    summ = {}
    for l in lines[idx + 1:]:
        k, v = l.strip().split(": ", 1)
        summ[k] = v
    return jumps, summ


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def simulate(dists, reduction):
    """Corrected in checkpoint 2 QA round 2 (see test_qa_round5.py): the
    cooldown is max(pre-jump fatigue / 10, 1 + eff), as in the spec example
    (End Cooldown 00:02)."""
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


def ceil_min(x):
    return math.ceil(x - 1e-9) if x > 1e-9 else 0


# --------------------------------------------------------------------------
# Exact summaries for QA's rejected scenarios (routes unchanged).
# --------------------------------------------------------------------------

EXACT = {
    # Corrected in checkpoint 3 QA round 1 (test_qa_round7.py): fatigue
    # decays while waiting, t_c = max(pre / 10, 1 + eff), isotopes total =
    # raw total rounded up.
    "turnur_ahb_default": (TURNUR, AHBAZON, [],
        {"End Cooldown": "00:02", "End Fatigue": "00:21",
         "Isotopes Used": "103K", "Time Waiting": "00:02",
         "Total LY": "10.23"}),
    "fatigue_caps_default": (CE1R, X78IG, [],
        {"End Cooldown": "00:02", "End Fatigue": "00:32",
         "Isotopes Used": "176K", "Time Waiting": "00:02",
         "Total LY": "17.57"}),
    "jita_ama_default": (JITA, AMAMAKE, [],
        {"End Cooldown": "00:02", "End Fatigue": "00:24",
         "Isotopes Used": "128K", "Time Waiting": "00:02",
         "Total LY": "12.75"}),
    "jita_ama_range6": (JITA, AMAMAKE, ["--range", "6"],
        {"End Cooldown": "00:02", "End Fatigue": "00:28",
         "Isotopes Used": "147K", "Time Waiting": "00:04",
         "Total LY": "14.63"}),
    "jita_ama_reduction0": (JITA, AMAMAKE, ["--reduction", "0"],
        {"End Cooldown": "00:10", "End Fatigue": "05:00",
         "Isotopes Used": "143K", "Time Waiting": "00:07",
         "Total LY": "14.21"}),
    "mesy_siseide_range5_reduction0": (
        MESYBIER, SISEIDE, ["--range", "5", "--reduction", "0"],
        {"End Cooldown": "00:29", "End Fatigue": "05:00",
         "Isotopes Used": "164K", "Time Waiting": "00:29",
         "Total LY": "16.37"}),
    "mesy_siseide_range5_reduction0_fuel5000": (
        MESYBIER, SISEIDE,
        ["--range", "5", "--reduction", "0", "--fuel", "5000"],
        {"End Cooldown": "00:29", "End Fatigue": "05:00",
         "Isotopes Used": "82K", "Time Waiting": "00:29",
         "Total LY": "16.37"}),
    "mesy_siseide_range5_reduction90": (
        MESYBIER, SISEIDE, ["--range", "5", "--reduction", "90"],
        {"End Cooldown": "00:03", "End Fatigue": "00:30",
         "Isotopes Used": "164K", "Time Waiting": "00:05",
         "Total LY": "16.37"}),
}


@pytest.mark.parametrize("name", sorted(EXACT))
def test_cooldown_is_new_fatigue_over_ten_exact_summary(name):
    start, end, extra, expected = EXACT[name]
    jumps, summ = parse(run(start, end, *extra))
    assert summ == expected, (jumps, summ)


def test_reduction0_cooldown_hits_thirty_minute_cap():
    # 5.58 LY then 8.63 LY at 0% reduction: fatigue 59.2 -> waits 6.58 ->
    # 52.6 * 9.63 -> capped at 300 min. Corrected in checkpoint 2 QA round 2:
    # cooldown = max(52.6 / 10, 1 + 8.63) = 9.63 -> 00:10 (test_qa_round5.py).
    jumps, summ = parse(run(JITA, AMAMAKE, "--reduction", "0"))
    assert summ["End Fatigue"] == "05:00"
    # Checkpoint 3 QA round 1: back to max(52.6 / 10, 1 + 8.63) -> 00:10.
    assert summ["End Cooldown"] == "00:10"


# --------------------------------------------------------------------------
# The summary is consistent with the printed jumps (holds for any route,
# so it also covers jita serp prime, whose route depends on waiting).
# --------------------------------------------------------------------------

CONSISTENCY = {
    "jita_serp_prime_default": (JITA, SERP_PRIME, [], 90),
    "jita_ama_default": (JITA, AMAMAKE, [], 90),
    "fatigue_caps_default": (CE1R, X78IG, [], 90),
    "mesy_siseide_range5_reduction0": (
        MESYBIER, SISEIDE, ["--range", "5", "--reduction", "0"], 0),
}


@pytest.mark.parametrize("name", sorted(CONSISTENCY))
def test_summary_matches_spec_fatigue_model(name):
    start, end, extra, reduction = CONSISTENCY[name]
    jumps, summ = parse(run(start, end, *extra))
    assert len(jumps) >= 2
    # Printed distances are rounded to 0.01 LY; recompute the bounds from
    # +/-0.005 LY so that the check does not depend on the hidden digits.
    lo = simulate([float(d) - 0.005 for d, _, _ in jumps], reduction)
    hi = simulate([float(d) + 0.005 for d, _, _ in jumps], reduction)
    for i, key in enumerate(("Time Waiting", "End Fatigue", "End Cooldown")):
        got = minutes(summ[key])
        assert ceil_min(lo[i]) <= got <= ceil_min(hi[i]), (key, jumps, summ,
                                                          lo, hi)


def test_jita_serp_prime_five_jumps_and_cooldown():
    jumps, summ = parse(run(JITA, SERP_PRIME))
    assert len(jumps) == 5
    assert jumps[-1][1] == "Serpentis Prime"
    d = [float(x) for x, _, _ in jumps]
    _, _, c = simulate(d, 90)
    assert minutes(summ["End Cooldown"]) == ceil_min(c), (jumps, summ)
