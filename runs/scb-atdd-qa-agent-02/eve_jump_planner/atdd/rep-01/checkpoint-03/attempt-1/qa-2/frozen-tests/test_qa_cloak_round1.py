"""Acceptance tests for QA round 1 feedback on the --cloak checkpoint.

1. After taking a gate, the cloak jump must go to a *different* system; a
   0.00 LY "jump" into the gate's destination system is not a valid jump.
2. Security on GO lines is the raw security rounded to 1 decimal with the
   sign kept (Doril, -0.0143, prints as "-0.0").
"""
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
SENDAYA = "Sendaya V - CONCORD Bureau"
AAM1A = "AAM-1A II - Moon 11 - Archangels Testing Facilities"
NDQ0D = "N-DQ0D IV - Trust Partners Trading Post"

GO_RE = re.compile(r"^GO: (.+) \((-?\d+\.\d)\) -> (.+) \((-?\d+\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(\d+K isotopes\)$")


def plan(start, end, *extra, timeout=55):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout)


def lines(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


def summary(cd, fat, iso, wait, ly):
    return ["SUMMARY:",
            f"  End Cooldown: {cd}",
            f"  End Fatigue: {fat}",
            f"  Isotopes Used: {iso}",
            f"  Time Waiting: {wait}",
            f"  Total LY: {ly}"]


# ---------------------------------------------------------------------------
# Problem 1: no 0 LY jump into the gate's destination system
# ---------------------------------------------------------------------------

def test_cloak_turnur_ahbazon_exact_route():
    proc = plan(TURNUR, AHBAZON, "--range", "5", "--reduction", "50",
                "--cloak")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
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
    ] + summary("00:06", "02:40", "101K", "00:04", "10.04")


def test_cloak_jump_after_gate_never_targets_gate_destination():
    proc = plan(TURNUR, AHBAZON, "--range", "5", "--reduction", "50",
                "--cloak")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    gate_dest = None
    for line in out:
        m = GO_RE.match(line)
        if m:
            gate_dest = m.group(3)
            continue
        m = JUMP_RE.match(line)
        if m:
            assert float(m.group(1)) > 0.0, line
            assert m.group(2) != gate_dest, (gate_dest, line)
            gate_dest = None


# ---------------------------------------------------------------------------
# Problem 2: negative security sign kept on GO lines
# ---------------------------------------------------------------------------

def test_cloak_go_line_keeps_negative_zero_security_aam1a():
    proc = plan(SENDAYA, AAM1A, "--cloak")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
        f"START: {SENDAYA}",
        "UNDOCK",
        "GO: Sendaya (0.3) -> Doril (-0.0)",
        "JUMP 3.31 LY: AAM-1A (34K isotopes)",
        f"DOCK: {AAM1A}",
    ] + summary("00:02", "00:14", "34K", "00:00", "3.31")


def test_cloak_go_line_keeps_negative_zero_security_ndq0d():
    proc = plan(SENDAYA, NDQ0D, "--cloak")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
        f"START: {SENDAYA}",
        "UNDOCK",
        "GO: Sendaya (0.3) -> Doril (-0.0)",
        "JUMP 9.49 LY: N-DQ0D (95K isotopes)",
        f"DOCK: {NDQ0D}",
    ] + summary("00:02", "00:20", "95K", "00:00", "9.49")
