"""Acceptance tests for checkpoint 3: high-security (HS) destinations.

A jump freighter cannot jump into HS. To return to an HS destination the
plan jumps to a non-HS "entry" system that has a station and a stargate
leading (through HS only) to the destination, docks at the station of that
system that is closest to the stargate, then undocks and gates in::

    UNDOCK
    JUMP <ly> LY: <entry> (<n>K isotopes)
    DOCK: <entry station closest to the gate>
    UNDOCK
    GO: <entry> (<sec>) -> <HS system> (<sec>) -> ... -> <destination> (<sec>)
    DOCK: <destination station>

Entry preference: by default (``--max-extra-gates 0``) the entry systems
needing the fewest HS gates are considered; ``--max-extra-gates N`` /
``-gates N`` allows up to N more gates when that gives a station closer to
the entrance gate. Ordering: distance station->entrance gate, then fewest
HS gates, then fewest jumps, waiting, LY, names.

Scenarios were chosen from the shipped SDE (stargate / station positions
from mapDenormalize / staStations) so that the entry system, the dock
station and the HS gate path are unique. Single-jump scenarios are pinned
exactly. The summary covers the jumps only (gating does not add LY, fuel or
fatigue).

The spec writes the gate line as ``<System>(<Sec>)``; the previous
checkpoint printed ``<System> (<Sec>)``. GO lines are compared after
normalising the optional space before ``(``.
"""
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

MERCOMESIER = "Mercomesier III - Federal Defense Union Logistic Support"
OLETTIERS = "Olettiers VII - Moon 20 - Expert Distribution Retail Center"
RANNOZE = "Rannoze V - Moon 16 - Nugoeihuvi Corporation Development Studio"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"

ORVOLLE = "Orvolle I - Federation Navy Assembly Plant"  # 0.7
MESYBIER = "Mesybier II - TransStellar Shipping Storage"  # 0.47 -> 0.5
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"  # 0.9
SHOKAL = "Shokal VIII - Nugoeihuvi Corporation Development Studio"  # 0.499

OULLEY_ST = "Oulley IV - Federation Navy Assembly Plant"  # 35 km to gate
MURETHAND_ST = "Murethand VIII - Moon 2 - Federation Customs Assembly Plant"
YVANGIER_ST = "Yvangier VIII - X-Sense Chemical Storage"  # 26 km to gate
IGNOITTON_ST = "Ignoitton V - Moon 13 - Federation Customs Logistic Support"
AHBAZON_ST = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"
PASSARI_ST = "Passari VIII - Joint Harvesting Food Packaging"
ZATAMAKA_ST = "Zatamaka X - Moon 2 - CONCORD Bureau"

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")


def run_proc(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)


def norm(line):
    line = line.rstrip()
    if line.startswith("GO:"):
        line = re.sub(r"\s*\(", " (", line)
        line = re.sub(r"\)\s*->\s*", ") -> ", line)
        line = re.sub(r"^GO:\s*", "GO: ", line)
    return line


def run(start, end, *extra):
    proc = run_proc(start, end, *extra)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return [norm(l) for l in proc.stdout.strip().splitlines()]


def single_jump_plan(start, ly, entry, iso, entry_station, go, end,
                     cooldown, fatigue):
    return [
        f"START: {start}",
        "UNDOCK",
        f"JUMP {ly} LY: {entry} ({iso}K isotopes)",
        f"DOCK: {entry_station}",
        "UNDOCK",
        go,
        f"DOCK: {end}",
        "SUMMARY:",
        f"  End Cooldown: {cooldown}",
        f"  End Fatigue: {fatigue}",
        f"  Isotopes Used: {iso}K",
        "  Time Waiting: 00:00",
        f"  Total LY: {ly}",
    ]


# --------------------------------------------------------------------------
# Exact single-jump plans
# --------------------------------------------------------------------------

def test_hs_destination_one_gate_exact_output():
    # Orvolle (0.7) is entered from Oulley (0.3); Oulley IV is 35 km from
    # the Orvolle gate, Oulley IV - Moon 1 is 832 km away.
    assert run(MERCOMESIER, ORVOLLE) == single_jump_plan(
        MERCOMESIER, "2.35", "Oulley", 24, OULLEY_ST,
        "GO: Oulley (0.3) -> Orvolle (0.7)", ORVOLLE, "00:02", "00:13")


def test_hs_destination_default_uses_fewest_gates():
    # Murethand is the only non-HS station system one gate from Mesybier,
    # even though its station is ~6.2M km from the gate.
    assert run(MERCOMESIER, MESYBIER) == single_jump_plan(
        MERCOMESIER, "8.74", "Murethand", 88, MURETHAND_ST,
        "GO: Murethand (0.3) -> Mesybier (0.5)", MESYBIER, "00:02", "00:19")


def test_max_extra_gates_one_prefers_closer_station():
    # Allowing one extra gate: Oulley (35 km to gate, 2 gates) beats
    # Murethand (6.2M km, 1 gate).
    assert run(MERCOMESIER, MESYBIER, "--max-extra-gates", "1") == \
        single_jump_plan(
            MERCOMESIER, "2.35", "Oulley", 24, OULLEY_ST,
            "GO: Oulley (0.3) -> Orvolle (0.7) -> Mesybier (0.5)",
            MESYBIER, "00:02", "00:13")


def test_max_extra_gates_two_prefers_even_closer_station():
    # Two extra gates: Yvangier VIII (26 km to the Charmerout gate, 3 gates)
    # beats Oulley (35 km, 2 gates). Yvangier V (785k km) is not used.
    assert run(MERCOMESIER, MESYBIER, "--max-extra-gates", "2") == \
        single_jump_plan(
            MERCOMESIER, "9.16", "Yvangier", 92, YVANGIER_ST,
            "GO: Yvangier (0.4) -> Charmerout (0.6) -> Caslemon (0.6) -> "
            "Mesybier (0.5)",
            MESYBIER, "00:02", "00:20")


def test_short_gates_flag_is_alias():
    long_ = run(MERCOMESIER, MESYBIER, "--max-extra-gates", "1")
    short = run(MERCOMESIER, MESYBIER, "-gates", "1")
    assert short == long_
    assert f"DOCK: {OULLEY_ST}" in short


def test_explicit_zero_extra_gates_equals_default():
    assert run(MERCOMESIER, MESYBIER, "--max-extra-gates", "0") == \
        run(MERCOMESIER, MESYBIER)


def test_jita_default_three_gates_exact_output():
    assert run(OLETTIERS, JITA) == single_jump_plan(
        OLETTIERS, "2.07", "Ignoitton", 21, IGNOITTON_ST,
        "GO: Ignoitton (0.4) -> Iyen-Oursta (0.8) -> Perimeter (1.0) -> "
        "Jita (0.9)",
        JITA, "00:02", "00:13")


def test_jita_one_extra_gate_exact_output():
    # Ahbazon VIII - Moon 2 is 94 km from the Hykkota gate (4 HS gates).
    assert run(OLETTIERS, JITA, "-gates", "1") == single_jump_plan(
        OLETTIERS, "9.95", "Ahbazon", 100, AHBAZON_ST,
        "GO: Ahbazon (0.4) -> Hykkota (0.8) -> Ansila (0.9) -> "
        "Ikuchi (1.0) -> Jita (0.9)",
        JITA, "00:02", "00:20")


def test_rounded_high_sec_destination_shokal():
    # Shokal is 0.499 -> 0.5 (HS). Zatamaka X - Moon 2 is 201 km from the
    # Shokal gate; the other Zatamaka stations are millions of km away.
    assert run(RANNOZE, SHOKAL) == single_jump_plan(
        RANNOZE, "1.48", "Zatamaka", 15, ZATAMAKA_ST,
        "GO: Zatamaka (0.4) -> Shokal (0.5)", SHOKAL, "00:02", "00:12")


# --------------------------------------------------------------------------
# Structural checks
# --------------------------------------------------------------------------

def test_jita_two_extra_gates_uses_passari():
    # Passari VIII is 29 km from the Litiura gate (5 HS gates), closer than
    # Ahbazon VIII (94 km, 4 gates).
    lines = run(OLETTIERS, JITA, "--max-extra-gates", "2")
    assert lines[0] == f"START: {OLETTIERS}"
    idx = lines.index("SUMMARY:")
    body = lines[1:idx]
    assert body[-4:] == [
        f"DOCK: {PASSARI_ST}",
        "UNDOCK",
        "GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> "
        "Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)",
        f"DOCK: {JITA}",
    ], body
    m = JUMP_RE.match(body[-5])
    assert m and m.group(2) == "Passari", body
    # Only the final leg contains a gate line.
    assert sum(1 for l in body if l.startswith("GO:")) == 1


def test_hs_destination_never_jumps_into_high_sec():
    lines = run(OLETTIERS, JITA, "--max-extra-gates", "1")
    jumps = [JUMP_RE.match(l).group(2) for l in lines if JUMP_RE.match(l)]
    assert jumps and "Jita" not in jumps


def test_low_sec_destination_unchanged_by_max_extra_gates():
    plain = run(TURNUR, ISBRABATA)
    with_flag = run(TURNUR, ISBRABATA, "--max-extra-gates", "3")
    assert with_flag == plain
    assert not any(l.startswith("GO:") for l in with_flag)
