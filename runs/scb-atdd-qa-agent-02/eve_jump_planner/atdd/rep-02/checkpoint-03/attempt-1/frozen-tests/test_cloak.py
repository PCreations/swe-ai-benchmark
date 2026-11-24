"""Acceptance tests for checkpoint 2: the `--cloak` gate-then-jump option.

After undocking, a pilot may warp to a stargate, take it (once per undock)
and jump from cloak in the neighbouring system.  Gate usage is printed as:

    GO: <System 1> (<sec rounded to 1>) -> <System 2> (<sec rounded to 1>)

Exercised only through the public CLI: `python did_he_say_jump.py ...`.
The SDE files are read here only to verify gate adjacency / security / LY.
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

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55
LY_METERS = 9_460_730_472_580_800.0

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
BRIN = "Brin VI - Moon 14 - Kaalakiota Corporation Warehouse"
ARAYAR = "Arayar VIII - Moon 2 - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
BG1LG = "B-G1LG VI - Moon 3 - True Power Mining Outpost"

GO_RE = re.compile(r"GO: (.+) \((-?\d+\.\d)\) -> (.+) \((-?\d+\.\d)\)")
JUMP_RE = re.compile(r"JUMP (\d+\.\d\d) LY: (.+) \((\d[\d,]*)K isotopes\)")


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
            pos = tuple(float(row[k]) / LY_METERS for k in ("x", "y", "z"))
            systems[sid] = (row["solarSystemName"], float(row["security"]), pos)
            by_name[row["solarSystemName"]] = sid
    gates = defaultdict(set)
    with bz2.open(SDE / "mapSolarSystemJumps.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            gates[int(row["fromSolarSystemID"])].add(int(row["toSolarSystemID"]))
    station_sys = {}
    with bz2.open(SDE / "staStations.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            station_sys[row["stationName"]] = int(float(row["solarSystemID"]))
    return systems, by_name, gates, station_sys


def sec_ok(printed: str, actual: float) -> bool:
    val = float(printed)
    candidates = {math.floor(actual * 10 + 0.5) / 10, round(actual, 1)}
    return any(abs(val - c) < 1e-9 for c in candidates)


def check_cloak_route(out, start_station, end_station, rng):
    """Verify structural/physical validity of a --cloak plan. Returns jump count."""
    systems, by_name, gates, station_sys = sde()
    assert out[0] == f"START: {start_station}"
    current = station_sys[start_station]
    i = 1
    jumps = 0
    total_ly = 0.0
    while out[i] != "SUMMARY:":
        assert out[i] == "UNDOCK", out
        i += 1
        origin = current
        if out[i].startswith("GO: "):
            m = GO_RE.fullmatch(out[i])
            assert m, out[i]
            a, a_sec, b, b_sec = m.groups()
            assert a == systems[current][0], (out[i], systems[current][0])
            assert b in by_name, out[i]
            b_sid = by_name[b]
            assert b_sid in gates[current], f"{a} and {b} are not gate-connected"
            assert sec_ok(a_sec, systems[current][1]), out[i]
            assert sec_ok(b_sec, systems[b_sid][1]), out[i]
            origin = b_sid
            i += 1
        # Only one gate per undock: the next line must be the jump.
        m = JUMP_RE.fullmatch(out[i])
        assert m, f"expected JUMP line, got {out[i]!r}\n{out}"
        ly = float(m.group(1))
        dest = by_name[m.group(2)]
        real = math.dist(systems[origin][2], systems[dest][2])
        assert abs(real - ly) <= 0.006, (out[i], real)
        assert ly <= rng + 1e-9
        total_ly += ly
        jumps += 1
        i += 1
        assert out[i].startswith("DOCK: "), out[i]
        dock = out[i][len("DOCK: "):]
        assert station_sys.get(dock) == dest, (dock, m.group(2))
        current = dest
        i += 1
    assert out[i - 1] == f"DOCK: {end_station}"
    summary = out[i:]
    assert len(summary) == 6, summary
    m = re.fullmatch(r"  Total LY: (\d+\.\d\d)", summary[5])
    assert m and abs(float(m.group(1)) - total_ly) <= 0.006 * jumps + 1e-9, summary
    return jumps


# ---------------------------------------------------------------------------
# Exact examples
# ---------------------------------------------------------------------------

def test_cloak_gate_to_isbrabata_makes_single_jump_to_ahbazon():
    # Without --cloak this needs 2 jumps (10.21 LY direct).  Through the
    # Turnur -> Isbrabata gate Ahbazon is 9.30 LY away (shortest gate option).
    out = ok("--start", TURNUR, "--end", AHBAZON, "--cloak")
    assert out == [
        f"START: {TURNUR}",
        "UNDOCK",
        "GO: Turnur (0.4) -> Isbrabata (0.4)",
        "JUMP 9.30 LY: Ahbazon (94K isotopes)",
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:20",
        "  Isotopes Used: 94K",
        "  Time Waiting: 00:00",
        "  Total LY: 9.30",
    ]


def test_cloak_with_short_range_uses_only_gate_in_range():
    # Range 5: Brin is 5.23 LY from Turnur; only via Uisper (4.83 LY) is it reachable in one jump.
    out = ok("--start", TURNUR, "--end", BRIN, "--range", "5", "--cloak")
    assert out == [
        f"START: {TURNUR}",
        "UNDOCK",
        "GO: Turnur (0.4) -> Uisper (0.4)",
        "JUMP 4.83 LY: Brin (49K isotopes)",
        f"DOCK: {BRIN}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:15",
        "  Isotopes Used: 49K",
        "  Time Waiting: 00:00",
        "  Total LY: 4.83",
    ]


def test_cloak_flag_position_does_not_matter():
    a = ok("--cloak", "--start", TURNUR, "--end", AHBAZON)
    b = ok("--start", TURNUR, "--end", AHBAZON, "--cloak")
    assert a == b


def test_cloak_output_is_deterministic():
    a = ok("--start", TURNUR, "--end", ARAYAR, "--range", "5", "--cloak")
    b = ok("--start", TURNUR, "--end", ARAYAR, "--range", "5", "--cloak")
    assert a == b


# ---------------------------------------------------------------------------
# Multi-jump routes: validity and jump savings
# ---------------------------------------------------------------------------

def test_cloak_multi_jump_route_saves_a_jump():
    plain = ok("--start", TURNUR, "--end", ARAYAR, "--range", "5")
    assert sum(1 for l in plain if l.startswith("JUMP ")) == 3
    out = ok("--start", TURNUR, "--end", ARAYAR, "--range", "5", "--cloak")
    assert check_cloak_route(out, TURNUR, ARAYAR, 5) == 2
    assert any(l.startswith("GO: ") for l in out)


def test_cloak_routes_are_valid_and_never_longer():
    cases = [
        (TURNUR, AHBAZON, "5"),
        (JITA, AMAMAKE, "10"),
        (CE1R, BG1LG, "10"),
    ]
    for start, end, rng in cases:
        plain = ok("--start", start, "--end", end, "--range", rng)
        n_plain = sum(1 for l in plain if l.startswith("JUMP "))
        out = ok("--start", start, "--end", end, "--range", rng, "--cloak")
        n_cloak = check_cloak_route(out, start, end, int(rng))
        assert n_cloak <= n_plain, (start, end, rng, out)


# ---------------------------------------------------------------------------
# Without the flag nothing changes
# ---------------------------------------------------------------------------

def test_no_gate_lines_without_cloak_flag():
    for args in (
        ("--start", TURNUR, "--end", AHBAZON),
        ("--start", TURNUR, "--end", ARAYAR, "--range", "5"),
    ):
        out = ok(*args)
        assert not any(l.startswith("GO:") for l in out), out
