"""Checkpoint 2: --cloak (take one stargate right after undocking, then jump).

With --cloak, after each UNDOCK the pilot may take at most one stargate and
then jump from the gate's destination system.  Gate use is printed as
    GO: <System 1> (<sec rounded to 1>) -> <System 2> (<sec rounded to 1>)
"""
import bz2
import csv
import functools
import math

import pytest

from test_jump_planner import (
    AHBAZON,
    ISBRABATA,
    RENS,
    SDE,
    TURNUR,
    assert_dock_in_system,
    lines_of,
    plan,
    stations_by_system_name,
)

LY = 9_460_730_472_580_800.0

AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
RESBROKO = "Resbroko I - Moon 7 - Republic Fleet Assembly Plant"
DUDREDA = "Dudreda IV - Krusual Tribe Bureau"
TZVI = "Tzvi VI - 24th Imperial Crusade Logistic Support"


@functools.lru_cache(maxsize=None)
def universe():
    systems = {}
    by_name = {}
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="") as fh:
        for row in csv.DictReader(fh):
            sid = int(row["solarSystemID"])
            pos = (float(row["x"]) / LY, float(row["y"]) / LY, float(row["z"]) / LY)
            systems[sid] = (row["solarSystemName"], pos, float(row["security"]))
            by_name[row["solarSystemName"]] = sid
    gates = set()
    with bz2.open(SDE / "mapSolarSystemJumps.csv.bz2", "rt", newline="") as fh:
        for row in csv.DictReader(fh):
            a = systems[int(row["fromSolarSystemID"])][0]
            b = systems[int(row["toSolarSystemID"])][0]
            gates.add((a, b))
    return systems, by_name, gates


def sec_text(name):
    systems, by_name, _ = universe()
    return f"{round(systems[by_name[name]][2], 1):.1f}"


def dist(a, b):
    systems, by_name, _ = universe()
    return math.dist(systems[by_name[a]][1], systems[by_name[b]][1])


def jump_target(line):
    return line.split(": ", 1)[1].rsplit(" (", 1)[0]


# ---------------------------------------------------------------------------
# Exact single-leg routes made possible by one gate (range 5)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "start, start_sys, gate_sys, end, end_sys, jump",
    [
        # high sec -> high sec gate, then jump (cloak works "anywhere")
        (RENS, "Rens", "Frarn", RESBROKO, "Resbroko",
         "JUMP 4.37 LY: Resbroko (44K isotopes)"),
        (AMAMAKE, "Amamake", "Dal", DUDREDA, "Dudreda",
         "JUMP 4.70 LY: Dudreda (47K isotopes)"),
        (ISBRABATA, "Isbrabata", "Kurniainen", TZVI, "Tzvi",
         "JUMP 4.05 LY: Tzvi (41K isotopes)"),
    ],
    ids=["rens-frarn-resbroko", "amamake-dal-dudreda", "isbrabata-kurniainen-tzvi"],
)
def test_cloak_single_gate_enables_single_jump(start, start_sys, gate_sys, end, end_sys, jump):
    out = lines_of(plan(start, end, "--range", "5", "--cloak"))
    iso = jump.rsplit("(", 1)[1].split(" ")[0]
    ly = jump.split(" ")[1]
    assert out == [
        f"START: {start}",
        "UNDOCK",
        f"GO: {start_sys} ({sec_text(start_sys)}) -> {gate_sys} ({sec_text(gate_sys)})",
        jump,
        f"DOCK: {end}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:15",
        f"Isotopes Used: {iso}",
        "Time Waiting: 00:00",
        f"Total LY: {ly}",
    ]


def test_cloak_go_line_literal_format():
    res = plan(RENS, RESBROKO, "--range", "5", "--cloak")
    assert res.returncode == 0, res.stderr
    raw = [ln.rstrip() for ln in res.stdout.strip().splitlines()]
    assert raw[2] == "GO: Rens (0.9) -> Frarn (0.8)"
    assert raw[3] == "JUMP 4.37 LY: Resbroko (44K isotopes)"
    res = plan(ISBRABATA, TZVI, "--range", "5", "--cloak")
    assert res.returncode == 0, res.stderr
    raw = [ln.rstrip() for ln in res.stdout.strip().splitlines()]
    assert raw[2] == "GO: Isbrabata (0.4) -> Kurniainen (0.1)"


def test_without_cloak_no_gates_are_used():
    out = lines_of(plan(RENS, RESBROKO, "--range", "5"))
    assert not any(ln.startswith("GO:") for ln in out)
    assert sum(ln.startswith("JUMP ") for ln in out) == 2


def test_cloak_not_needed_single_jump_unchanged_count():
    # A direct single jump is already optimal; cloak cannot make it fewer jumps.
    out = lines_of(plan(TURNUR, ISBRABATA, "--cloak"))
    jumps = [ln for ln in out if ln.startswith("JUMP ")]
    assert len(jumps) == 1
    assert jump_target(jumps[0]) == "Isbrabata"
    # Summary block is "SUMMARY:" + 5 lines, so the final DOCK is out[-7].
    assert out[-7] == f"DOCK: {ISBRABATA}"
    assert out[-6] == "SUMMARY:"


# ---------------------------------------------------------------------------
# Structural invariants on multi-leg routes
# ---------------------------------------------------------------------------

def check_cloak_route(out, start, start_sys, end):
    _, _, gates = universe()
    assert out[0] == f"START: {start}"
    summary = out.index("SUMMARY:")
    body = out[1:summary]
    assert body[-1] == f"DOCK: {end}"
    current = start_sys
    total_ly = 0.0
    i = 0
    legs = 0
    while i < len(body):
        assert body[i] == "UNDOCK", body
        i += 1
        if body[i].startswith("GO: "):
            text = body[i][len("GO: "):]
            left, right = text.split(" -> ")
            a, a_sec = left.rsplit(" (", 1)
            b, b_sec = right.rsplit(" (", 1)
            assert a == current, body[i]
            assert a_sec == sec_text(a) + ")", body[i]
            assert b_sec == sec_text(b) + ")", body[i]
            assert (a, b) in gates, f"no stargate {a} -> {b}"
            current = b
            i += 1
        assert body[i].startswith("JUMP "), body
        target = jump_target(body[i])
        d = dist(current, target)
        assert body[i].split(" ")[1] == f"{d:.2f}", (body[i], d)
        total_ly += d
        current = target
        i += 1
        assert body[i].startswith("DOCK: "), body
        assert_dock_in_system(body[i], current)
        i += 1
        legs += 1
    assert out[-1] == f"Total LY: {total_ly:.2f}"
    return legs


@pytest.mark.parametrize(
    "start, start_sys, end, extra",
    [
        (TURNUR, "Turnur", AHBAZON, ["--range", "5"]),
        (JITA, "Jita", AMAMAKE, ["--reduction", "0"]),
        (RENS, "Rens", AHBAZON, ["--range", "6"]),
    ],
    ids=["turnur-ahbazon-r5", "jita-amamake", "rens-ahbazon-r6"],
)
def test_cloak_route_is_well_formed_and_not_longer(start, start_sys, end, extra):
    plain = lines_of(plan(start, end, *extra))
    cloak = lines_of(plan(start, end, *extra, "--cloak"))
    legs = check_cloak_route(cloak, start, start_sys, end)
    plain_legs = sum(ln.startswith("JUMP ") for ln in plain)
    assert legs <= plain_legs
    # at most one GO per undock
    assert sum(ln.startswith("GO: ") for ln in cloak) <= legs


def test_cloak_output_is_deterministic():
    a = plan(TURNUR, AHBAZON, "--range", "5", "--cloak")
    b = plan(TURNUR, AHBAZON, "--range", "5", "--cloak")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_cloak_still_rejects_invalid_end():
    # Checkpoint 3: high sec is now a valid end; pochven is still rejected.
    from test_jump_planner import KRIRALD
    res = plan(TURNUR, KRIRALD, "--cloak")
    assert res.returncode != 0
    assert "SUMMARY" not in res.stdout
