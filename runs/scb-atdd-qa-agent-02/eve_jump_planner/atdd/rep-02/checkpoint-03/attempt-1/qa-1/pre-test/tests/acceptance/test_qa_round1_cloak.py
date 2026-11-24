"""Acceptance tests reproducing QA round 1 findings for checkpoint 2 (--cloak).

Exercised only through the public CLI: `python did_he_say_jump.py ...`.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
SENDAYA = "Sendaya V - CONCORD Bureau"
AAM1A = "AAM-1A II - Moon 11 - Archangels Testing Facilities"
NDQ0D = "N-DQ0D IV - Trust Partners Trading Post"


def ok(*args):
    r = subprocess.run(
        [sys.executable, str(PROGRAM), *args, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    return [l.rstrip() for l in r.stdout.strip("\n").splitlines()]


# QA #1: after taking a gate the jump must leave the system the gate led into;
# a 0.00 LY "jump" into the gate's destination system is not a jump.
def test_cloak_never_jumps_into_the_gate_destination_system():
    out = ok("--start", TURNUR, "--end", AHBAZON,
             "--range", "5", "--reduction", "50", "--cloak")
    assert not any(l.startswith("JUMP 0.00 LY") for l in out), out
    for i, line in enumerate(out):
        if line.startswith("GO: "):
            gate_dest = line.split(" -> ", 1)[1].rsplit(" (", 1)[0]
            nxt = out[i + 1]
            assert nxt.startswith("JUMP "), out
            jump_dest = nxt.split(" LY: ", 1)[1].rsplit(" (", 1)[0]
            assert jump_dest != gate_dest, out


def test_cloak_turnur_ahbazon_range5_reduction50_exact_route():
    out = ok("--start", TURNUR, "--end", AHBAZON,
             "--range", "5", "--reduction", "50", "--cloak")
    assert out == [
        f"START: {TURNUR}",
        "UNDOCK",
        "GO: Turnur (0.4) -> Isbrabata (0.4)",
        "JUMP 2.20 LY: Egghelende (22K isotopes)",
        "DOCK: Egghelende IV - Moon 1 - FedMart Warehouse",
        "UNDOCK",
        "GO: Egghelende (0.4) -> Jel (0.6)",
        "JUMP 3.57 LY: Schoorasana (36K isotopes)",
        "DOCK: Schoorasana VI - Moon 1 - CBD Corporation Storage",
        "UNDOCK",
        "GO: Schoorasana (0.4) -> Mormelot (0.2)",
        "JUMP 4.27 LY: Ahbazon (43K isotopes)",
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:06",
        "  End Fatigue: 02:40",
        "  Isotopes Used: 101K",
        "  Time Waiting: 00:04",
        "  Total LY: 10.04",
    ]


# QA #2: a small negative security keeps its sign when rounded (-0.0).
@pytest.mark.parametrize(
    "end, jump, summary",
    [
        (AAM1A, "JUMP 3.31 LY: AAM-1A (34K isotopes)",
         ["00:02", "00:14", "34K", "00:00", "3.31"]),
        (NDQ0D, "JUMP 9.49 LY: N-DQ0D (95K isotopes)",
         ["00:02", "00:20", "95K", "00:00", "9.49"]),
    ],
    ids=["aam1a", "ndq0d"],
)
def test_cloak_go_line_keeps_negative_zero_security(end, jump, summary):
    out = ok("--start", SENDAYA, "--end", end, "--cloak")
    assert out == [
        f"START: {SENDAYA}",
        "UNDOCK",
        "GO: Sendaya (0.3) -> Doril (-0.0)",
        jump,
        f"DOCK: {end}",
        "SUMMARY:",
        f"  End Cooldown: {summary[0]}",
        f"  End Fatigue: {summary[1]}",
        f"  Isotopes Used: {summary[2]}",
        f"  Time Waiting: {summary[3]}",
        f"  Total LY: {summary[4]}",
    ]
