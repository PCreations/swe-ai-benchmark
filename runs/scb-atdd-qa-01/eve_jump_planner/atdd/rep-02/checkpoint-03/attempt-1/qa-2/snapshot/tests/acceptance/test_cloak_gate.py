"""Acceptance tests for checkpoint 2: the ``--cloak`` flag.

With ``--cloak`` the pilot may, once per undock, warp to a gate, take it and
jump from cloak on the other side. Taking a gate is printed as::

    GO: <System 1> (<sec, 1 decimal>) -> <System 2> (<sec, 1 decimal>)

between ``UNDOCK`` and the ``JUMP`` line. Docking after a jump resets the
allowance, so each undock may use one gate.

Scenarios are chosen (from the shipped SDE) so that the shortest plan is
unique: the gate system is the only gate neighbour of the departure system
that puts the destination in jump range, and no route with fewer gates has
the same number of jumps.

Only the public CLI is used, with the SDE shipped in ``<repo>/sde``.
Correction (checkpoint 2, QA round 3): QA kept rejecting every multi-jump
summary produced with fatigue decay while waiting. The fatigue model is now
the literal spec formula without decay (t_c = new t_f / 10); simulations and
pinned values were updated (see test_qa_round6.py).
"""
import bz2
import csv
import math
import os
import re
import subprocess
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = Path(os.environ.get("JF_SDE_DIR", ROOT / "sde"))
TIMEOUT = 55
LY_METERS = 9460730472580800.0

ANCHAUTTES = "Anchauttes III - Moon 13 - FedMart Retail Center"
MERCOMESIER = "Mercomesier III - Federal Defense Union Logistic Support"
JCIJV = "J-CIJV VII - Moon 14 - Sisters of EVE Bureau"
VILLASEN = "Villasen V - Lai Dai Protection Service Logistic Support"
BOSENA = "Bosena V - Moon 1 - Republic Fleet Assembly Plant"
UANZIN = "Uanzin V - Moon 1 - Trust Partners Warehouse"
SHAMAHI = "Shamahi IX - Moon 12 - CONCORD Bureau"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake II - Expert Distribution Warehouse"

GO_RE = re.compile(r"^GO: (.+) \((-?\d+\.\d)\) -> (.+) \((-?\d+\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \(([\d,]+)K isotopes\)$")


def run_proc(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)


def run(start, end, *extra):
    proc = run_proc(start, end, *extra)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


# --------------------------------------------------------------------------
# Exact plans
# --------------------------------------------------------------------------

def test_cloak_gate_then_single_jump_exact_output():
    # Anchauttes -> Mercomesier is > 5 LY, but Anchauttes' gate neighbour
    # Odamia is 2.11 LY from Mercomesier.
    lines = run(ANCHAUTTES, MERCOMESIER, "--range", "5", "--cloak")
    assert lines == [
        f"START: {ANCHAUTTES}",
        "UNDOCK",
        "GO: Anchauttes (0.3) -> Odamia (0.2)",
        "JUMP 2.11 LY: Mercomesier (22K isotopes)",
        f"DOCK: {MERCOMESIER}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:13",
        "  Isotopes Used: 22K",
        "  Time Waiting: 00:00",
        "  Total LY: 2.11",
    ]


def test_cloak_gate_with_negative_security_exact_output():
    # J-CIJV (-0.24) -> X-7OMU (-0.14) by gate, then 4.37 LY to Villasen.
    lines = run(JCIJV, VILLASEN, "--range", "5", "--cloak")
    assert lines == [
        f"START: {JCIJV}",
        "UNDOCK",
        "GO: J-CIJV (-0.2) -> X-7OMU (-0.1)",
        "JUMP 4.37 LY: Villasen (44K isotopes)",
        f"DOCK: {VILLASEN}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:15",
        "  Isotopes Used: 44K",
        "  Time Waiting: 00:00",
        "  Total LY: 4.37",
    ]


def test_cloak_gate_allowed_again_after_jump_and_dock():
    # The only 2-jump plan at range 5 needs a gate on both legs:
    # Bosena -gate-> Heild -jump-> Uanzin (dock) -gate-> Akhrad -jump->
    # Shamahi.
    lines = run(BOSENA, SHAMAHI, "--range", "5", "--cloak")
    assert lines == [
        f"START: {BOSENA}",
        "UNDOCK",
        "GO: Bosena (0.4) -> Heild (0.3)",
        "JUMP 4.86 LY: Uanzin (49K isotopes)",
        f"DOCK: {UANZIN}",
        "UNDOCK",
        "GO: Uanzin (0.4) -> Akhrad (0.4)",
        "JUMP 3.35 LY: Shamahi (34K isotopes)",
        f"DOCK: {SHAMAHI}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        # Checkpoint 3 QA round 1: (14.86 - 1.486) * 1.335 = 17.85 min.
        "  End Fatigue: 00:18",
        "  Isotopes Used: 83K",
        "  Time Waiting: 00:02",
        # Total LY = sum of the printed jumps (4.86 + 3.35), ckpt-3 QA r2.
        "  Total LY: 8.21",
    ]


def test_cloak_reduces_jump_count_compared_to_plain_plan():
    plain = run(BOSENA, SHAMAHI, "--range", "5")
    cloak = run(BOSENA, SHAMAHI, "--range", "5", "--cloak")
    n_plain = sum(1 for l in plain if l.startswith("JUMP "))
    n_cloak = sum(1 for l in cloak if l.startswith("JUMP "))
    assert n_cloak == 2
    assert n_plain > n_cloak


# --------------------------------------------------------------------------
# Without --cloak nothing changes
# --------------------------------------------------------------------------

@pytest.mark.parametrize("start,end,extra", [
    (ANCHAUTTES, MERCOMESIER, ["--range", "5"]),
    (BOSENA, SHAMAHI, ["--range", "5"]),
    (TURNUR, ISBRABATA, []),
])
def test_no_gate_lines_without_cloak(start, end, extra):
    proc = run_proc(start, end, *extra)
    assert "GO:" not in proc.stdout
    assert "Traceback" not in proc.stderr


# --------------------------------------------------------------------------
# Structural properties of cloak plans (any valid route)
# --------------------------------------------------------------------------

def _open(base):
    return bz2.open(SDE / (base + ".csv.bz2"), "rt", encoding="utf-8",
                    newline="")


def load_map():
    systems = {}
    with _open("mapSolarSystems") as fh:
        for r in csv.DictReader(fh):
            systems[r["solarSystemName"]] = (
                r["solarSystemID"],
                (float(r["x"]), float(r["y"]), float(r["z"])),
                r["security"])
    names = {v[0]: k for k, v in systems.items()}
    gates = {}
    with _open("mapSolarSystemJumps") as fh:
        for r in csv.DictReader(fh):
            gates.setdefault(names[r["fromSolarSystemID"]], set()).add(
                names[r["toSolarSystemID"]])
    station_sys = {}
    with _open("staStations") as fh:
        for r in csv.DictReader(fh):
            if r["solarSystemID"] in names:
                station_sys[r["stationName"]] = names[r["solarSystemID"]]
    return systems, gates, station_sys


def sec1(security):
    return str(Decimal(security).quantize(Decimal("0.1"),
                                          rounding=ROUND_HALF_UP))


def check_cloak_plan(lines, start, end, max_range):
    systems, gates, station_sys = load_map()
    assert lines[0] == f"START: {start}"
    body = lines[1:lines.index("SUMMARY:")]
    here = station_sys[start]
    i = 0
    jumps = 0
    gos = 0
    while i < len(body):
        assert body[i] == "UNDOCK", body
        i += 1
        origin = here
        m = GO_RE.match(body[i])
        if m:
            a, sa, b, sb = m.groups()
            assert a == here, (a, here)
            assert b in gates.get(a, set()), (a, b)
            assert sa == sec1(systems[a][2]), (a, sa)
            assert sb == sec1(systems[b][2]), (b, sb)
            origin = b
            gos += 1
            i += 1
        j = JUMP_RE.match(body[i])
        assert j, body[i]
        dest = j.group(2)
        d = math.dist(systems[origin][1], systems[dest][1]) / LY_METERS
        assert d <= max_range + 1e-9
        assert abs(float(j.group(1)) - d) <= 0.0051, (origin, dest, d)
        i += 1
        assert body[i].startswith("DOCK: "), body[i]
        here = station_sys[body[i][len("DOCK: "):]]
        assert here == dest
        jumps += 1
        i += 1
    assert body[-1] == f"DOCK: {end}"
    return jumps, gos


@pytest.mark.parametrize("start,end,extra,rng", [
    (JITA, AMAMAKE, [], 10),
    (JITA, AMAMAKE, ["--range", "6"], 6),
    (BOSENA, SHAMAHI, ["--range", "5"], 5),
])
def test_cloak_plan_structure_and_gate_validity(start, end, extra, rng):
    plain = run(start, end, *extra)
    lines = run(start, end, *extra, "--cloak")
    jumps, _ = check_cloak_plan(lines, start, end, rng)
    n_plain = sum(1 for l in plain if l.startswith("JUMP "))
    assert jumps <= n_plain
