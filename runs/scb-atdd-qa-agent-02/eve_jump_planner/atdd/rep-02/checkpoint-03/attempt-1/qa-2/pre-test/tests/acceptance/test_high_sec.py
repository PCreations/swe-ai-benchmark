"""Acceptance tests for checkpoint 3: high-security (HS) destinations.

A Jump Freighter cannot jump into HS, so for an HS destination the plan:
  1. picks a non-HS entry system (with a station) gated to HS that needs the
     fewest HS gates to reach the destination,
  2. docks at the entry system's station CLOSEST to that entrance stargate,
  3. undocks and gates through HS to the destination:
         GO: <Sys 1> (<sec>) -> <Sys 2> (<sec>) -> ... -> <Dest> (<sec>)
     and finally docks at the destination station.

``--max-extra-gates`` / ``-gates`` N allows up to N more HS gates than the
minimum when that gives a shorter station->entrance-gate warp.  Preference:
  Distance to entrance gate > Min HS Gates > Min Jumps > Min Wait > LY > names

Expected jump legs are obtained by running the (already-specified) low-sec
planner to the expected entry station, so the jump portion must coincide.
The SDE is read here only to verify gate adjacency and security levels.
"""
import bz2
import csv
import math
import re
import subprocess
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
AMARR = "Amarr VIII (Oris) - Emperor Family Academy"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
NEY = "Ney X - Moon 15 - CBD Corporation Storage"

# Entry stations (closest station to the entrance gate in the entry system).
AMI = "Ami XI - Moon 1 - Emperor Family Bureau"                      # 3 gates to Amarr
NAGUTON = "Naguton VIII - Moon 1 - Sisters of EVE Academy"           # 4 gates, 7.8 AU warp
FASWIBA = "Faswiba VII - Moon 4 - The Scope Development Studio"      # 5 gates, ~0 AU warp
IGNOITTON = "Ignoitton V - Moon 13 - Federation Customs Logistic Support"  # 3 gates to Jita
AHBAZON_GATE_STATION = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"  # 4 gates to Jita
EGGHELENDE = "Egghelende IV - Moon 1 - FedMart Warehouse"            # 4 gates to Ney

GO_ITEM_RE = re.compile(r"(.+?) ?\((-?\d+\.\d)\)")


def run(*args):
    return subprocess.run(
        [sys.executable, str(PROGRAM), *args, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def ok(*args):
    r = run(*args)
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    return [l.rstrip() for l in r.stdout.strip("\n").splitlines()]


@lru_cache(maxsize=None)
def sde():
    systems = {}
    by_name = {}
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            sid = int(float(row["solarSystemID"]))
            systems[sid] = (row["solarSystemName"], float(row["security"]))
            by_name[row["solarSystemName"]] = sid
    gates = defaultdict(set)
    with bz2.open(SDE / "mapSolarSystemJumps.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            a, b = int(row["fromSolarSystemID"]), int(row["toSolarSystemID"])
            gates[a].add(b)
            gates[b].add(a)
    station_sys = {}
    with bz2.open(SDE / "staStations.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            station_sys[row["stationName"]] = int(float(row["solarSystemID"]))
    return systems, by_name, gates, station_sys


def rsec(sec):
    return math.floor(sec * 10 + 0.5) / 10


def system_of(station):
    systems, _, _, station_sys = sde()
    return systems[station_sys[station]][0]


@lru_cache(maxsize=None)
def lowsec_plan(start, entry_station, extra=()):
    return tuple(ok("--start", start, "--end", entry_station, *extra))


def parse_go(line):
    assert line.startswith("GO: "), line
    items = line[len("GO: "):].split(" -> ")
    out = []
    for it in items:
        m = GO_ITEM_RE.fullmatch(it)
        assert m, f"bad GO item {it!r} in {line!r}"
        out.append((m.group(1), m.group(2)))
    return out


def check_hs_plan(out, start, end, entry_station, gate_count, extra=()):
    """Full check: jump legs == low-sec plan to entry station, then GO path."""
    systems, by_name, gates, _ = sde()
    ref = list(lowsec_plan(start, entry_station, tuple(extra)))
    si = ref.index("SUMMARY:")
    jump_part, summary = ref[:si], ref[si:]
    assert jump_part[-1] == f"DOCK: {entry_station}"
    expected_len = len(jump_part) + 3 + len(summary)
    assert len(out) == expected_len, "\n".join(out)
    assert out[:si] == jump_part, "\n".join(out)
    assert out[si] == "UNDOCK", "\n".join(out)
    path = parse_go(out[si + 1])
    assert out[si + 2] == f"DOCK: {end}", "\n".join(out)
    assert out[si + 3:] == summary, "\n".join(out)

    # GO path: entry system -> HS systems via stargates -> destination system.
    assert path[0][0] == system_of(entry_station)
    assert path[-1][0] == system_of(end)
    assert len(path) == gate_count + 1, path
    ids = []
    for name, sec in path:
        assert name in by_name, name
        sid = by_name[name]
        assert float(sec) == pytest.approx(rsec(systems[sid][1])), (name, sec)
        ids.append(sid)
    for a, b in zip(ids, ids[1:]):
        assert b in gates[a], f"no stargate {systems[a][0]} -> {systems[b][0]}"
    # Only the entry system is non-HS; we never gate around outside HS.
    assert rsec(systems[ids[0]][1]) < 0.5
    for sid in ids[1:]:
        assert rsec(systems[sid][1]) >= 0.5, systems[sid]
    return path


# ---------------------------------------------------------------------------
# HS destinations are now accepted
# ---------------------------------------------------------------------------

def test_amarr_destination_default_uses_min_gate_entry():
    out = ok("--start", AHBAZON, "--end", AMARR)
    check_hs_plan(out, AHBAZON, AMARR, AMI, 3)


def test_amarr_extra_gate_one_prefers_closer_station():
    out = ok("--start", AHBAZON, "--end", AMARR, "--max-extra-gates", "1")
    check_hs_plan(out, AHBAZON, AMARR, NAGUTON, 4)


def test_amarr_extra_gates_two_does_not_add_a_jump_for_closer_station():
    # Corrected after QA round 1 (team decision): fewest jump-drive jumps beat
    # warp distance.  Faswiba (~0 AU) needs 2 jumps while 1-jump entries
    # (Ami 3 gates, Naguton 4 gates) are inside the budget, so Faswiba loses.
    out = ok("--start", AHBAZON, "--end", AMARR, "--max-extra-gates", "2")
    msg = "\n".join(out)
    jump_lines = [l for l in out if l.startswith("JUMP ")]
    assert len(jump_lines) == 1, msg
    assert f"DOCK: {FASWIBA}" not in out, msg
    go = [l for l in out if l.startswith("GO: ")]
    assert len(go) == 1 and go[0].endswith("Amarr (1.0)"), msg
    assert 4 <= len(parse_go(go[0])) <= 6, msg   # 3..5 HS gates


def test_short_gates_alias_matches_long_flag():
    a = ok("--start", AHBAZON, "--end", AMARR, "--max-extra-gates", "1")
    b = ok("--start", AHBAZON, "--end", AMARR, "-gates", "1")
    assert a == b


def test_explicit_zero_extra_gates_matches_default():
    a = ok("--start", AHBAZON, "--end", AMARR)
    b = ok("--start", AHBAZON, "--end", AMARR, "--max-extra-gates", "0")
    assert a == b


def test_jita_destination_default():
    out = ok("--start", TURNUR, "--end", JITA)
    check_hs_plan(out, TURNUR, JITA, IGNOITTON, 3)


def test_jita_destination_extra_gate_keeps_single_jump():
    # Corrected after QA round 1 (team decision): fewest jump-drive jumps beat
    # warp distance.  The Ahbazon entry (4 gates) needs 2 jumps from Turnur,
    # while Ignoitton (3 gates) is 1 jump, so Ahbazon must not be chosen.
    out = ok("--start", TURNUR, "--end", JITA, "-gates", "1")
    msg = "\n".join(out)
    jump_lines = [l for l in out if l.startswith("JUMP ")]
    assert len(jump_lines) == 1, msg
    assert f"DOCK: {AHBAZON_GATE_STATION}" not in out, msg
    go = [l for l in out if l.startswith("GO: ")]
    assert len(go) == 1 and go[0].endswith("Jita (0.9)"), msg
    assert 4 <= len(parse_go(go[0])) <= 5, msg   # 3..4 HS gates


def test_jita_destination_options_still_apply():
    extra = ("--fuel", "2500", "--reduction", "50", "--range", "8")
    out = ok("--start", TURNUR, "--end", JITA, *extra)
    check_hs_plan(out, TURNUR, JITA, IGNOITTON, 3, extra)


def test_end_rounding_to_high_sec_is_treated_as_high_sec():
    # Ney security 0.457 rounds to 0.5 -> HS destination.
    out = ok("--start", TURNUR, "--end", NEY)
    check_hs_plan(out, TURNUR, NEY, EGGHELENDE, 4)


def test_hs_destination_output_is_deterministic():
    a = ok("--start", TURNUR, "--end", JITA, "-gates", "1")
    b = ok("--start", TURNUR, "--end", JITA, "-gates", "1")
    assert a == b


def test_extra_gates_has_no_effect_on_low_sec_destination():
    a = ok("--start", TURNUR, "--end", AHBAZON)
    b = ok("--start", TURNUR, "--end", AHBAZON, "--max-extra-gates", "3")
    assert a == b
    assert not any(l.startswith("GO: ") for l in b)


def test_invalid_extra_gates_value_rejected():
    r = run("--start", AHBAZON, "--end", AMARR, "--max-extra-gates", "abc")
    assert r.returncode != 0
    assert "SUMMARY:" not in r.stdout
