"""Acceptance tests for the --cloak option (checkpoint 2).

Behaviour under test (public CLI only):
  * ``--cloak`` lets the freighter, once per undock, take one stargate and
    then jump immediately from the system on the other side of the gate.
  * Docking after a jump re-enables the gate trick for the next undock.
  * A gate use is printed between UNDOCK and JUMP as
        GO: <System 1> (<sec 1dp>) -> <System 2> (<sec 1dp>)
  * Without ``--cloak`` no gates are ever used.
"""
import bz2
import csv
import math
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"
LY_METERS = 9460730472580800.0

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
DANTUMI = "Dantumi III - Hyasyoda Corporation Refinery"
AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
LAMAA = "Lamaa IX - Moon 23 - Ducia Foundry Mineral Reserve"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VIII - Expert Distribution Warehouse"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
BG1LG = "B-G1LG VI - Moon 3 - True Power Mining Outpost"

GO_RE = re.compile(
    r"GO: (\S(?:.*\S)?) \((-?\d+\.\d)\) -> (\S(?:.*\S)?) \((-?\d+\.\d)\)$")
JUMP_RE = re.compile(r"JUMP (\d+\.\d\d) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")


def plan(start, end, *extra, timeout=55):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout)


def lines(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


# ---------------------------------------------------------------------------
# Independent SDE reader used to verify route validity
# ---------------------------------------------------------------------------

class Map:
    def __init__(self):
        def rd(name):
            return csv.DictReader(bz2.open(SDE / f"{name}.csv.bz2", "rt",
                                           newline="", encoding="utf-8"))
        self.by_name = {}
        self.pos = {}
        self.sec = {}
        self.region = {}
        for r in rd("mapSolarSystems"):
            try:
                pos = tuple(float(r[k]) / LY_METERS for k in "xyz")
                sec = float(r["security"])
            except (ValueError, KeyError):
                continue
            sid = r["solarSystemID"]
            self.by_name[r["solarSystemName"]] = sid
            self.pos[sid] = pos
            self.sec[sid] = sec
            self.region[sid] = r["regionID"]
        self.adj = defaultdict(set)
        for r in rd("mapSolarSystemJumps"):
            self.adj[r["fromSolarSystemID"]].add(r["toSolarSystemID"])
            self.adj[r["toSolarSystemID"]].add(r["fromSolarSystemID"])
        self.station_sys = {}
        for r in rd("staStations"):
            self.station_sys[r["stationName"]] = r["solarSystemID"]

    def dist(self, a, b):
        return math.dist(self.pos[a], self.pos[b])

    def sec_texts(self, sid):
        s = self.sec[sid]
        half_up = math.floor(s * 10 + 0.5 + 1e-9) / 10
        out = set()
        for v in (half_up, round(s, 1)):
            t = f"{v:.1f}"
            out.add(t)
            if t == "-0.0":
                out.add("0.0")
            if t == "0.0":
                out.add("-0.0")
        return out

    def jumpable(self, sid):
        if self.region[sid] == "10000070":
            return False
        name = [n for n, i in self.by_name.items() if i == sid][0]
        if name == "Zarzakh":
            return False
        return math.floor(self.sec[sid] * 10 + 0.5 + 1e-9) / 10 < 0.5


@pytest.fixture(scope="module")
def sde_map():
    return Map()


def parse_legs(out):
    """Split output into legs: list of (go_match_or_None, jump_line, dock)."""
    assert out[-6] == "SUMMARY:", out
    body = out[1:-6]
    legs = []
    i = 0
    while i < len(body):
        assert body[i] == "UNDOCK", (i, body)
        i += 1
        go = None
        if body[i].startswith("GO: "):
            go = GO_RE.match(body[i])
            assert go, body[i]
            i += 1
        assert body[i].startswith("JUMP "), (
            "after UNDOCK expect at most one GO line then a JUMP", body[i])
        jump = body[i]
        i += 1
        assert body[i].startswith("DOCK: "), body[i]
        legs.append((go, jump, body[i][len("DOCK: "):]))
        i += 1
    return legs


def check_route(m, start, end, rng, fuel, out):
    assert out[0] == f"START: {start}"
    legs = parse_legs(out)
    assert legs, out
    cur = m.station_sys[start]
    total = 0.0
    total_iso = 0.0
    for go, jump, dock in legs:
        origin = cur
        if go is not None:
            a, asec, b, bsec = go.groups()
            assert a in m.by_name and b in m.by_name, go.group(0)
            assert m.by_name[a] == cur, (
                "gate must be taken from the system we just undocked in",
                go.group(0))
            assert m.by_name[b] in m.adj[cur], ("not gate-connected",
                                                go.group(0))
            assert asec in m.sec_texts(m.by_name[a]), go.group(0)
            assert bsec in m.sec_texts(m.by_name[b]), go.group(0)
            origin = m.by_name[b]
        jm = JUMP_RE.match(jump)
        assert jm, jump
        ly = float(jm.group(1))
        target = m.by_name[jm.group(2)]
        assert m.jumpable(target), jump
        real = m.dist(origin, target)
        assert abs(real - ly) <= 0.0051, (jump, real)
        assert real <= rng + 1e-9, (jump, real)
        assert int(jm.group(3).replace(",", "")) == math.ceil(real * fuel / 1000 - 1e-9)
        assert m.station_sys[dock] == target, (dock, jump)
        total += real
        total_iso += real * fuel
        cur = target
    assert legs[-1][2] == end
    assert out[-1] == f"  Total LY: {total:.2f}"
    assert out[-3] == f"  Isotopes Used: {math.ceil(total_iso / 1000 - 1e-9):,}K"
    return legs


def summary(cd, fat, iso, wait, ly):
    return ["SUMMARY:",
            f"  End Cooldown: {cd}",
            f"  End Fatigue: {fat}",
            f"  Isotopes Used: {iso}",
            f"  Time Waiting: {wait}",
            f"  Total LY: {ly}"]


# ---------------------------------------------------------------------------
# Exact outputs: single jump only possible through one specific gate
# ---------------------------------------------------------------------------

def test_cloak_gate_then_jump_from_high_sec_neighbour():
    # Jita->Dantumi is 8.11 LY; only Sobaseki (gate from Jita) is within 5 LY.
    proc = plan(JITA, DANTUMI, "--range", "5", "--cloak")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
        f"START: {JITA}",
        "UNDOCK",
        "GO: Jita (0.9) -> Sobaseki (0.8)",
        "JUMP 4.19 LY: Dantumi (42K isotopes)",
        f"DOCK: {DANTUMI}",
    ] + summary("00:02", "00:15", "42K", "00:00", "4.19")


def test_cloak_gate_from_low_sec_into_high_sec_then_jump():
    # Amamake->Lamaa is 5.40 LY; only Osoggur (0.53 -> 0.5) is within 5 LY.
    proc = plan(AMAMAKE, LAMAA, "--range", "5", "--cloak")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
        f"START: {AMAMAKE}",
        "UNDOCK",
        "GO: Amamake (0.4) -> Osoggur (0.5)",
        "JUMP 4.93 LY: Lamaa (50K isotopes)",
        f"DOCK: {LAMAA}",
    ] + summary("00:02", "00:15", "50K", "00:00", "4.93")


def test_cloak_with_fuel_and_reduction_options():
    proc = plan(AMAMAKE, LAMAA, "--range", "5", "--cloak", "--fuel", "1000",
                "--reduction", "0")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
        f"START: {AMAMAKE}",
        "UNDOCK",
        "GO: Amamake (0.4) -> Osoggur (0.5)",
        "JUMP 4.93 LY: Lamaa (5K isotopes)",
        f"DOCK: {LAMAA}",
    ] + summary("00:06", "01:00", "5K", "00:00", "4.93")


def test_without_cloak_same_trip_has_no_route_and_no_gates():
    # Dantumi is unreachable from Jita at range 5 by jumps alone; gates are
    # only ever used when --cloak is given.
    proc = plan(JITA, DANTUMI, "--range", "5")
    assert proc.returncode != 0, proc.stdout
    assert "SUMMARY:" not in proc.stdout
    assert "GO:" not in proc.stdout


# ---------------------------------------------------------------------------
# Route validity with cloak on multi-jump routes
# ---------------------------------------------------------------------------

ROUTES = [
    (MESYBIER, SISEIDE, ("--range", "5")),
    (TURNUR, AHBAZON, ("--range", "5")),
    (TURNUR, AHBAZON, ()),
    (TURNUR, ISBRABATA, ()),
    (JITA, LAMAA, ("--range", "6")),
    (JITA, AMAMAKE, ("--range", "6", "--reduction", "0", "--fuel", "3000")),
]


@pytest.mark.parametrize("start,end,extra", ROUTES,
                         ids=[f"r{i}" for i in range(len(ROUTES))])
def test_cloak_routes_are_valid_and_never_need_more_jumps(sde_map, start, end,
                                                          extra):
    args = dict(zip(extra[::2], extra[1::2]))
    rng = int(args.get("--range", 10))
    fuel = int(args.get("--fuel", 10000))
    plain = plan(start, end, *extra)
    cloak = plan(start, end, *extra, "--cloak")
    assert plain.returncode == 0, plain.stderr
    assert cloak.returncode == 0, cloak.stderr
    plain_out, cloak_out = lines(plain), lines(cloak)
    assert not any(l.startswith("GO:") for l in plain_out)
    plain_legs = check_route(sde_map, start, end, rng, fuel, plain_out)
    cloak_legs = check_route(sde_map, start, end, rng, fuel, cloak_out)
    assert len(cloak_legs) <= len(plain_legs)


@pytest.mark.parametrize("start,end,rng,jumps", [
    (JITA, AMAMAKE, 6, 2),   # 3 jumps without cloak
    (JITA, LAMAA, 6, 3),     # 4 jumps without cloak
    (MESYBIER, SISEIDE, 5, 4),  # gates do not help here
], ids=["jita_amamake_r6", "jita_lamaa_r6", "mesybier_siseide_r5"])
def test_cloak_minimises_jump_count(sde_map, start, end, rng, jumps):
    # Fewest jumps is still the primary ranking criterion.
    proc = plan(start, end, "--range", str(rng), "--cloak")
    assert proc.returncode == 0, proc.stderr
    legs = check_route(sde_map, start, end, rng, 10000, lines(proc))
    assert len(legs) == jumps


def test_cloak_is_deterministic():
    a = plan(MESYBIER, SISEIDE, "--range", "5", "--cloak")
    b = plan(MESYBIER, SISEIDE, "--range", "5", "--cloak")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_cloak_long_route_valid_within_time(sde_map):
    try:
        proc = plan(CE1R, BG1LG, "--cloak", timeout=55)
    except subprocess.TimeoutExpired:
        pytest.fail("cloak route planning did not finish within 55 seconds")
    assert proc.returncode == 0, proc.stderr
    legs = check_route(sde_map, CE1R, BG1LG, 10, 10000, lines(proc))
    assert len(legs) == 9  # 11 jumps without cloak


# ---------------------------------------------------------------------------
# Validation still applies with --cloak
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("end", [
    JITA,
    "Kino VII - Moon 13 - Perun Clade Porevitium Vault",
    "Zarzakh - Deathless Custodians - The Fulcrum",
    "No Such Station Anywhere",
])
def test_cloak_invalid_end_rejected(end):
    proc = plan(TURNUR, end, "--cloak")
    assert proc.returncode != 0, proc.stdout
    assert "SUMMARY:" not in proc.stdout
