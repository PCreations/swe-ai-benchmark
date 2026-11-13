"""Acceptance tests for the ``--cloak`` option (gate-then-jump-from-cloak).

With ``--cloak`` the pilot may, once per undock, take a single stargate to an
adjacent system and jump from there. Each gate use is printed as::

    GO: <System 1> (<sec rounded to 1 dp>) -> <System 2> (<sec rounded to 1 dp>)

Structural checks use the SDE files (CSV data only, not program internals) to
verify gate adjacency, printed security and jump distances.
"""
import bz2
import csv
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

import pytest

from test_jump_planner import (
    AHBAZON,
    AURCEL_HS,
    PALMON,
    SDE_DIR,
    TURNUR,
    assert_output,
    lines_of,
    run,
)

LY_METERS = 9_460_730_472_580_800.0
BRIN = "Brin V - Moon 7 - Thukker Mix Factory"
SCHOORASANA = "Schoorasana VI - Moon 1 - CBD Corporation Storage"

GO_RE = re.compile(r"^GO: (.+) \((-?\d+\.\d)\) -> (.+) \((-?\d+\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \((\d+)K isotopes\)$")


def _open(name):
    return bz2.open(SDE_DIR / (name + ".bz2"), "rt", encoding="utf-8", newline="")


@lru_cache(maxsize=1)
def sde():
    systems = {}
    by_id = {}
    with _open("mapSolarSystems.csv") as fh:
        for r in csv.DictReader(fh):
            info = {
                "id": int(r["solarSystemID"]),
                "sec": float(r["security"]),
                "pos": tuple(float(r[k]) / LY_METERS for k in "xyz"),
            }
            systems[r["solarSystemName"]] = info
            by_id[info["id"]] = r["solarSystemName"]
    stations = {}
    with _open("staStations.csv") as fh:
        for r in csv.DictReader(fh):
            stations[r["stationName"]] = by_id.get(int(r["solarSystemID"]))
    gates = set()
    with _open("mapSolarSystemJumps.csv") as fh:
        for r in csv.DictReader(fh):
            gates.add((int(r["fromSolarSystemID"]), int(r["toSolarSystemID"])))
    return systems, stations, gates


def rsec(sec):
    return float(Decimal(repr(sec)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def check_cloak_route(proc, start, end, max_range):
    """Validate route structure; return list of (go_or_None, jump_dist)."""
    systems, stations, gates = sde()
    lines = lines_of(proc)
    assert lines[0] == f"START: {start}"
    current = stations[start]
    i = 1
    legs = []
    while lines[i] != "SUMMARY:":
        assert lines[i] == "UNDOCK", "\n".join(lines)
        i += 1
        origin = current
        go = None
        m = GO_RE.match(lines[i])
        if m:
            a, sa, b, sb = m.groups()
            assert a == current, f"GO must start from current system {current}: {lines[i]}"
            assert b in systems
            assert (systems[a]["id"], systems[b]["id"]) in gates, f"not gate-adjacent: {lines[i]}"
            assert float(sa) == pytest.approx(rsec(systems[a]["sec"]))
            assert float(sb) == pytest.approx(rsec(systems[b]["sec"]))
            go = (a, b)
            origin = b
            i += 1
        # Only one gate per undock.
        assert not lines[i].startswith("GO:"), "\n".join(lines)
        m = JUMP_RE.match(lines[i])
        assert m, f"expected JUMP line, got {lines[i]!r}\n" + "\n".join(lines)
        dist_s, target, _iso = m.groups()
        real = math.dist(systems[origin]["pos"], systems[target]["pos"])
        assert f"{real:.2f}" == dist_s, f"jump distance from {origin} to {target}"
        assert real <= max_range + 1e-9
        i += 1
        assert lines[i].startswith("DOCK: "), lines[i]
        dock = lines[i][len("DOCK: "):]
        assert stations.get(dock) == target, f"dock {dock!r} not in {target}"
        current = target
        legs.append((go, float(dist_s)))
        i += 1
    assert lines[i - 1] == f"DOCK: {end}"
    assert current == stations[end]
    total = [ln for ln in lines if ln.startswith("  Total LY: ")]
    assert total, "\n".join(lines)
    return legs


# ---------------------------------------------------------------- exact outputs


def test_cloak_gate_extends_range_single_jump():
    # Brin is 5.23 LY from Turnur (out of range 5) but 4.83 LY from Uisper,
    # which is one gate away. Uisper is the only such gate neighbour.
    proc = run(TURNUR, BRIN, "--range", 5, "--cloak")
    assert_output(
        proc,
        f"""
START: {TURNUR}
UNDOCK
GO: Turnur (0.4) -> Uisper (0.4)
JUMP 4.83 LY: Brin (49K isotopes)
DOCK: {BRIN}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:15
  Isotopes Used: 49K
  Time Waiting: 00:00
  Total LY: 4.83
""",
    )


def test_cloak_works_from_high_sec_start():
    # Aurcel (0.5) -> Egghelende (0.4) via gate, then 4.27 LY to Schoorasana
    # (5.14 LY direct, out of range 5).
    proc = run(AURCEL_HS, SCHOORASANA, "--range", 5, "--cloak")
    assert_output(
        proc,
        f"""
START: {AURCEL_HS}
UNDOCK
GO: Aurcel (0.5) -> Egghelende (0.4)
JUMP 4.27 LY: Schoorasana (43K isotopes)
DOCK: {SCHOORASANA}
SUMMARY:
  End Cooldown: 00:02
  End Fatigue: 00:15
  Isotopes Used: 43K
  Time Waiting: 00:00
  Total LY: 4.27
""",
    )


def test_without_cloak_no_gate_is_used():
    proc = run(TURNUR, BRIN, "--range", 5)
    lines = lines_of(proc)
    assert not any(ln.startswith("GO:") for ln in lines)
    assert len([ln for ln in lines if ln.startswith("JUMP ")]) == 2


# ---------------------------------------------------------------- structural


def test_cloak_structure_single_jump_brin():
    legs = check_cloak_route(run(TURNUR, BRIN, "--range", 5, "--cloak"), TURNUR, BRIN, 5)
    assert len(legs) == 1
    assert legs[0][0] == ("Turnur", "Uisper")


def test_cloak_reduces_jumps_default_range():
    # Without cloak Turnur -> Ahbazon needs 2 jumps; a gate to a neighbour
    # (e.g. Isbrabata, 9.30 LY from Ahbazon) allows a single jump.
    legs = check_cloak_route(run(TURNUR, AHBAZON, "--cloak"), TURNUR, AHBAZON, 10)
    assert len(legs) == 1
    assert legs[0][0] is not None


def test_cloak_can_be_reused_after_each_dock():
    # Turnur -> Palmon at range 5: 3 jumps without cloak, 2 with cloak.
    no_cloak = lines_of(run(TURNUR, PALMON, "--range", 5))
    assert len([ln for ln in no_cloak if ln.startswith("JUMP ")]) == 3
    proc = run(TURNUR, PALMON, "--range", 5, "--cloak")
    legs = check_cloak_route(proc, TURNUR, PALMON, 5)
    assert len(legs) == 2
    total = float(lines_of(proc)[-1].split(": ")[1])
    assert total == pytest.approx(sum(d for _, d in legs), abs=0.011)


def test_cloak_summary_isotopes_match_jumps():
    proc = run(TURNUR, PALMON, "--range", 5, "--cloak")
    lines = lines_of(proc)
    isos = [int(JUMP_RE.match(ln).group(3)) for ln in lines if ln.startswith("JUMP ")]
    assert f"  Isotopes Used: {sum(isos):,}K" in lines
