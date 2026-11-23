"""Acceptance tests for the --cloak option (checkpoint 2).

With --cloak, after each UNDOCK the pilot may warp to a gate in the current
system, take it, and jump immediately from the neighbouring system (once per
undock).  Each gate use prints:

    GO: <System 1> (<sec rounded to 1>) -> <System 2> (<sec rounded to 1>)
"""
import bz2
import csv
import math
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"
LY = 9460730472580800.0
TIMEOUT = 55

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
DANTUMI = "Dantumi IV - Moon 19 - Hyasyoda Corporation Mineral Reserve"
ISHOMILKEN = "Ishomilken VIII - Moon 2 - Perkone Factory"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"

GO_RE = re.compile(r"^GO: (.+) \((-?\d+\.\d)\) -> (.+) \((-?\d+\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \((\d[\d,]*)K isotopes\)$")


def run(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--sde", str(SDE),
           "--start", start, "--end", end, *extra]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                          text=True, timeout=TIMEOUT)


def ok_lines(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    return [l.strip() for l in proc.stdout.strip().splitlines() if l.strip()]


# ---------------------------------------------------------------- SDE helpers
@lru_cache(maxsize=None)
def systems():
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="") as fh:
        return {r["solarSystemName"]: r for r in csv.DictReader(fh)}


@lru_cache(maxsize=None)
def stations():
    with bz2.open(SDE / "staStations.csv.bz2", "rt", newline="") as fh:
        return {r["stationName"]: r for r in csv.DictReader(fh)}


@lru_cache(maxsize=None)
def gates():
    by_id = {r["solarSystemID"]: n for n, r in systems().items()}
    out = set()
    with bz2.open(SDE / "mapSolarSystemJumps.csv.bz2", "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            out.add((by_id[r["fromSolarSystemID"]], by_id[r["toSolarSystemID"]]))
    return out


def system_of_station(name):
    sid = stations()[name]["solarSystemID"]
    for n, r in systems().items():
        if r["solarSystemID"] == sid:
            return n
    raise KeyError(name)


def sys_dist(a, b):
    A, B = systems()[a], systems()[b]
    return math.sqrt(sum((float(A[k]) / LY - float(B[k]) / LY) ** 2 for k in "xyz"))


def sec_ok(name, printed):
    s = float(systems()[name]["security"])
    candidates = {math.floor(s * 10 + 0.5 + 1e-9) / 10, round(s, 1)}
    return any(abs(float(printed) - c) < 1e-9 for c in candidates)


def parse_legs(lines):
    """Return list of legs: dict(go=(from,to)|None, jump=(ly, sys), dock=str)."""
    assert lines[0].startswith("START: ")
    s = lines.index("SUMMARY:")
    body = lines[1:s]
    legs = []
    i = 0
    while i < len(body):
        assert body[i] == "UNDOCK", body
        i += 1
        go = None
        m = GO_RE.match(body[i])
        if m:
            go = m.groups()
            i += 1
        jm = JUMP_RE.match(body[i])
        assert jm, f"expected JUMP line, got {body[i]!r} in {body}"
        i += 1
        assert body[i].startswith("DOCK: "), body
        legs.append({"go": go, "ly": float(jm.group(1)), "to": jm.group(2),
                     "dock": body[i][len("DOCK: "):]})
        i += 1
    return legs


def summary(lines):
    s = lines.index("SUMMARY:")
    return dict(l.split(": ", 1) for l in lines[s + 1:])


def check_route_properties(start, end, lines, rng):
    legs = parse_legs(lines)
    assert legs, lines
    here = system_of_station(start)
    total = 0.0
    for leg in legs:
        origin = here
        if leg["go"] is not None:
            a, sa, b, sb = leg["go"]
            assert a == here, f"GO must start from the docked system {here}: {leg}"
            assert (a, b) in gates(), f"{a} -> {b} is not a stargate connection"
            assert sec_ok(a, sa), f"bad security for {a}: {sa}"
            assert sec_ok(b, sb), f"bad security for {b}: {sb}"
            origin = b
        d = sys_dist(origin, leg["to"])
        assert d <= rng + 1e-9, f"jump {origin}->{leg['to']} {d} exceeds range"
        assert abs(leg["ly"] - round(d, 2)) <= 0.0051, (leg, d)
        total += d
        assert system_of_station(leg["dock"]) == leg["to"], leg
        here = leg["to"]
    assert here == system_of_station(end)
    assert legs[-1]["dock"] == end
    assert abs(float(summary(lines)["Total LY"]) - round(total, 2)) <= 0.011
    return legs


# ---------------------------------------------------------------------- tests
def test_cloak_exact_output_jita_to_dantumi():
    # No direct route exists from Jita within 5 LY (fails without --cloak);
    # taking the Jita -> Sobaseki gate puts Dantumi at 4.19 LY.
    lines = ok_lines(run(JITA, DANTUMI, "--range", "5", "--cloak"))
    assert lines == [
        f"START: {JITA}",
        "UNDOCK",
        "GO: Jita (0.9) -> Sobaseki (0.8)",
        "JUMP 4.19 LY: Dantumi (42K isotopes)",
        f"DOCK: {DANTUMI}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:15",
        "Isotopes Used: 42K",
        "Time Waiting: 00:00",
        "Total LY: 4.19",
    ]


def test_cloak_summary_lines_are_indented():
    proc = run(JITA, DANTUMI, "--range", "5", "--cloak")
    raw = proc.stdout.splitlines()
    idx = raw.index("SUMMARY:")
    for l in raw[idx + 1:]:
        if l.strip():
            assert l.startswith("  ") and not l.startswith("   "), repr(l)


def test_without_cloak_no_route_for_same_trip():
    proc = run(JITA, DANTUMI, "--range", "5")
    assert proc.returncode != 0
    assert "SUMMARY" not in proc.stdout
    assert "GO:" not in proc.stdout


def test_cloak_picks_gate_minimising_distance():
    # Ishomilken is 5.06 LY from Jita; several gate neighbours are within 5 LY,
    # Ikuchi is the closest (4.62 LY).
    lines = ok_lines(run(JITA, ISHOMILKEN, "--range", "5", "--cloak"))
    assert lines[1:5] == [
        "UNDOCK",
        "GO: Jita (0.9) -> Ikuchi (1.0)",
        "JUMP 4.62 LY: Ishomilken (47K isotopes)",
        f"DOCK: {ISHOMILKEN}",
    ]
    assert summary(lines)["Total LY"] == "4.62"
    assert summary(lines)["Time Waiting"] == "00:00"


def test_no_go_lines_without_cloak():
    for args in ((TURNUR, AHBAZON, "--range", "5"), (TURNUR, ISBRABATA)):
        proc = run(*args)
        assert proc.returncode == 0, proc.stderr
        assert "GO:" not in proc.stdout


def test_cloak_multi_leg_route_is_valid():
    lines = ok_lines(run(TURNUR, AHBAZON, "--range", "5", "--cloak"))
    check_route_properties(TURNUR, AHBAZON, lines, 5)


def test_cloak_short_route_is_valid():
    lines = ok_lines(run(TURNUR, ISBRABATA, "--cloak"))
    check_route_properties(TURNUR, ISBRABATA, lines, 10)


def test_cloak_route_never_worse_than_plain_route():
    plain = ok_lines(run(TURNUR, AHBAZON, "--range", "5"))
    cloak = ok_lines(run(TURNUR, AHBAZON, "--range", "5", "--cloak"))

    def key(lines):
        s = summary(lines)
        h, m = s["Time Waiting"].split(":")
        return (int(h) * 60 + int(m), float(s["Total LY"]))

    assert key(cloak) <= key(plain), (cloak, plain)
    assert len(parse_legs(cloak)) <= len(parse_legs(plain))


def test_cloak_combines_with_other_options():
    lines = ok_lines(run(JITA, DANTUMI, "--cloak", "--range", "5",
                         "--fuel", "1000", "--reduction", "0"))
    assert "GO: Jita (0.9) -> Sobaseki (0.8)" in lines
    assert "JUMP 4.19 LY: Dantumi (5K isotopes)" in lines
    s = summary(lines)
    assert s["Isotopes Used"] == "5K"
    assert s["End Cooldown"] == "00:06"   # 1 + 4.19
    assert s["End Fatigue"] == "00:52"    # 10 * (1 + 4.19) = 51.9
