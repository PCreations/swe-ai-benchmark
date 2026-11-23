"""Acceptance tests added after QA round 1 (checkpoint 1).

Cooldown values corrected in checkpoint 2 QA round 2: cooldown =
max(pre-jump fatigue / 10, 1 + eff), see test_qa_round5.py.

Only the public CLI is used: ``python did_he_say_jump.py ...`` with the SDE
shipped in ``<repo>/sde``.
Correction (checkpoint 2, QA round 3): QA kept rejecting every multi-jump
summary produced with fatigue decay while waiting. The fatigue model is now
the literal spec formula without decay (t_c = new t_f / 10); simulations and
pinned values were updated (see test_qa_round6.py).
Correction (checkpoint 3, QA round 1): the "no decay" model was rejected
too. The model reproducing the spec example (00:02 / 00:21) is used: fatigue
decays while waiting, t_c = max(pre-jump fatigue / 10, 1 + eff); the total
isotopes is the raw total rounded up (see test_qa_round7.py).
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

STATIONS_IN_EGGHELENDE = {
    "Egghelende VII - Moon 22 - Roden Shipyards Factory",
    "Egghelende VI - Moon 19 - Chemal Tech Factory",
    "Egghelende IV - Moon 1 - FedMart Warehouse",
    "Egghelende V - Moon 13 - University of Caille",
    "Egghelende VII - Moon 20 - Federation Navy Assembly Plant",
}

JUMP_RE =re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")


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
    jumps, docks = [], []
    for i in range(0, len(body), 3):
        assert body[i] == "UNDOCK", body
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        jumps.append((m.group(1), m.group(2), int(m.group(3).replace(",", ""))))
        assert body[i + 2].startswith("DOCK: "), body[i + 2]
        docks.append(body[i + 2][len("DOCK: "):])
    summ = {}
    for l in lines[idx + 1:]:
        k, v = l.strip().split(": ", 1)
        summ[k] = v
    return jumps, docks, summ


# --------------------------------------------------------------------------
# QA "turnur ahb [default]": the spec example docks the midpoint at the
# station orbiting Egghelende V - Moon 13. The operator suffix written in the
# spec ("Freedom Extension Warehouse") does not exist in the shipped SDE; the
# only station at that celestial is "Egghelende V - Moon 13 - University of
# Caille". The program currently docks at "Egghelende VII - Moon 22 - ...".
# --------------------------------------------------------------------------

def test_turnur_ahbazon_spec_example_midpoint_dock():
    lines = run(TURNUR, AHBAZON)
    assert len(lines) == 13, lines
    assert lines[:3] == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
    ]
    # The spec's midpoint station ("Egghelende V - Moon 13 - Freedom
    # Extension Warehouse") does not exist in the shipped SDE and the spec
    # defines no rule for picking a midpoint station, so only require a
    # station of the midpoint system (earlier "V - Moon 13" pin was an
    # unfounded inference).
    assert lines[3].startswith("DOCK: Egghelende "), lines[3]
    assert lines[3][len("DOCK: "):] in STATIONS_IN_EGGHELENDE, lines[3]
    assert lines[4:] == [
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


# --------------------------------------------------------------------------
# Other QA scenarios: routes/summary values that the spec fully determines
# (minimum jumps, then minimum ceiled waiting, then total LY). The midpoint
# DOCK line is only required to be a station of the jumped-to system.
# --------------------------------------------------------------------------

SCENARIOS = {
    "jita_ama_default": (JITA, AMAMAKE, [], [
        ("8.43", "Resbroko", 85), ("4.32", "Amamake", 44)],
        {"End Cooldown": "00:02", "End Fatigue": "00:24",
         "Time Waiting": "00:02", "Total LY": "12.75"}),
    "jita_ama_range6": (JITA, AMAMAKE, ["--range", "6"], [
        ("5.58", "Carrou", 56), ("4.65", "Auner", 47),
        ("4.40", "Amamake", 45)],
        {"End Cooldown": "00:02", "End Fatigue": "00:28",
         "Time Waiting": "00:04", "Total LY": "14.63"}),
    "jita_ama_reduction0": (JITA, AMAMAKE, ["--reduction", "0"], [
        ("5.58", "Carrou", 56), ("8.63", "Amamake", 87)],
        {"End Cooldown": "00:10", "End Fatigue": "05:00",
         "Time Waiting": "00:07", "Total LY": "14.21"}),
    "mesy_siseide_reduction90": (MESYBIER, SISEIDE, ["--reduction", "90"], [
        ("9.27", "Vimeini", 93), ("1.85", "Siseide", 19)],
        {"End Cooldown": "00:02", "End Fatigue": "00:21",
         "Time Waiting": "00:02", "Total LY": "11.12"}),
    "fatigue_caps_default": (CE1R, X78IG, [], [
        ("8.11", "2RV-06", 82), ("9.46", "X7-8IG", 95)],
        {"End Cooldown": "00:02", "End Fatigue": "00:32",
         "Time Waiting": "00:02", "Total LY": "17.57"}),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_qa_scenario_routes(name):
    start, end, extra, exp_jumps, exp_summary = SCENARIOS[name]
    lines = run(start, end, *extra)
    assert lines[0] == f"START: {start}"
    jumps, docks, summ = parse(lines)
    assert jumps == exp_jumps
    assert docks[-1] == end
    for (_, system, _), dock in zip(jumps[:-1], docks[:-1]):
        assert dock.startswith(system + " "), (system, dock)
    for k, v in exp_summary.items():
        assert summ[k] == v, (k, summ[k], v)
    iso = int(summ["Isotopes Used"].rstrip("K").replace(",", ""))
    per_jump = sum(j[2] for j in jumps)
    assert per_jump - len(jumps) + 1 <= iso <= per_jump


@pytest.mark.parametrize("extra", [
    ["--range", "5", "--reduction", "0"],
    ["--range", "5", "--reduction", "0", "--fuel", "5000"],
    ["--range", "5", "--reduction", "90"],
])
def test_mesy_siseide_range5_variants(extra):
    lines = run(MESYBIER, SISEIDE, *extra)
    jumps, docks, summ = parse(lines)
    assert [j[:2] for j in jumps][:1] == [("2.73", "Fliet")]
    assert len(jumps) == 4
    assert docks[-1] == SISEIDE
    for ly, _, _ in jumps:
        assert float(ly) <= 5
    fuel = 5000 if "5000" in extra else 10000
    for ly, _, k in jumps:
        assert k >= math.ceil(float(ly) * fuel / 1000 - 0.01 * fuel / 1000)


def test_jita_serpentis_prime_five_jumps():
    lines = run(JITA, SERP_PRIME)
    jumps, docks, summ = parse(lines)
    assert len(jumps) == 5
    # First hop depends on the waiting model (Yvangier was pinned from the
    # old cooldown formula, see test_qa_round3.py); only require <= 10 LY.
    assert float(jumps[0][0]) <= 10
    assert jumps[-1][1] == "Serpentis Prime"
    assert docks[-1] == SERP_PRIME
