"""Acceptance tests for high-sec destinations (checkpoint 3).

Behaviour under test (public CLI only):
  * ``--end`` may now be a station in high sec (rounded security >= 0.5).
  * The freighter jumps to the non-HS "entrance" system that is closest (in
    high-sec gates) to the destination and has a station plus a stargate into
    high sec, docks at the station *closest to that stargate*, undocks and
    gates through high sec to the destination, then docks at ``--end``.
  * The gate trip is printed after the final UNDOCK as
        GO: <System 1> (<sec>) -> <System 2> (<sec>) -> ...
    (one chained line, or several linked GO lines).
  * ``--max-extra-gates``/``-gates`` N: accept entrances needing up to N more
    high-sec gates than the minimum if their station is closer to the gate.
    Ranking (QA round 1 team decision): within min+N HS gates, jumps >
    waiting > LY > names; station->gate distance only picks the station.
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

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
LAMAA = "Lamaa IX - Moon 23 - Ducia Foundry Mineral Reserve"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
OSOGGUR = "Osoggur VI - Urban Management Information Center"

AMAMAKE_ENTRY = "Amamake III - Paragon Fulfillment Center"
BOSBOGER_ENTRY = "Bosboger VI - Moon 7 - Republic Security Services Assembly Plant"
IGNOITTON_ENTRY = "Ignoitton V - Moon 13 - Federation Customs Logistic Support"
AHBAZON_ENTRY = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"

JUMP_RE = re.compile(
    r"JUMP (\d+\.\d\d) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")
HOP_RE = re.compile(r"(\S(?:.*?\S)?) ?\((-?\d+\.\d)\)$")


def plan(start, end, *extra, timeout=55):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout)


def lines(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


# ---------------------------------------------------------------------------
# Independent SDE reader
# ---------------------------------------------------------------------------

class Map:
    def __init__(self):
        def rd(name):
            return csv.DictReader(bz2.open(SDE / f"{name}.csv.bz2", "rt",
                                           newline="", encoding="utf-8"))
        self.by_name, self.name, self.pos = {}, {}, {}
        self.sec, self.region = {}, {}
        for r in rd("mapSolarSystems"):
            try:
                pos = tuple(float(r[k]) / LY_METERS for k in "xyz")
                sec = float(r["security"])
            except (ValueError, KeyError):
                continue
            sid = r["solarSystemID"]
            self.by_name[r["solarSystemName"]] = sid
            self.name[sid] = r["solarSystemName"]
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

    def rounded(self, sid):
        return math.floor(self.sec[sid] * 10 + 0.5 + 1e-9) / 10

    def is_hs(self, sid):
        return self.rounded(sid) >= 0.5

    def sec_texts(self, sid):
        out = set()
        for v in (self.rounded(sid), round(self.sec[sid], 1)):
            t = f"{v:.1f}"
            out.add(t)
            if t in ("0.0", "-0.0"):
                out |= {"0.0", "-0.0"}
        return out

    def jumpable(self, sid):
        return (self.region[sid] != "10000070"
                and self.name[sid] != "Zarzakh" and not self.is_hs(sid))


@pytest.fixture(scope="module")
def sde_map():
    return Map()


# ---------------------------------------------------------------------------
# Output parsing / validation
# ---------------------------------------------------------------------------

def parse_hs_output(out):
    """Return (jump_legs, gate_chain, final_dock).

    jump_legs: list of (origin_override_or_None, jump_line, dock)
    gate_chain: list of (system name, sec text) from the GO lines after the
    last UNDOCK (linked GO lines are merged).
    """
    assert out[0].startswith("START: "), out
    assert out[-6] == "SUMMARY:", out
    body = out[1:-6]
    assert body[-1].startswith("DOCK: "), body
    last_undock = max(i for i, l in enumerate(body) if l == "UNDOCK")
    gos = body[last_undock + 1:-1]
    assert gos and all(l.startswith("GO: ") for l in gos), (
        "after the final UNDOCK expect GO line(s) then the final DOCK", body)
    chain = []
    for g in gos:
        hops = []
        for part in g[len("GO: "):].split(" -> "):
            m = HOP_RE.match(part.strip())
            assert m, (part, g)
            hops.append((m.group(1), m.group(2)))
        assert len(hops) >= 2, g
        if chain:
            assert chain[-1][0] == hops[0][0], ("GO lines must link", gos)
            hops = hops[1:]
        chain += hops
    legs = []
    i = 0
    jb = body[:last_undock]
    while i < len(jb):
        assert jb[i] == "UNDOCK", (i, jb)
        i += 1
        go = None
        if jb[i].startswith("GO: "):
            go = jb[i]
            i += 1
        assert jb[i].startswith("JUMP "), jb[i]
        jump = jb[i]
        i += 1
        assert jb[i].startswith("DOCK: "), jb[i]
        legs.append((go, jump, jb[i][len("DOCK: "):]))
        i += 1
    return legs, chain, body[-1][len("DOCK: "):]


def check_hs_route(m, start, end, out, *, rng=10, fuel=10000,
                   entry_station=None, gates=None):
    legs, chain, final_dock = parse_hs_output(out)
    assert out[0] == f"START: {start}"
    assert final_dock == end
    assert legs, "at least one jump is needed to reach the entrance"
    cur = m.station_sys[start]
    total = 0.0
    total_iso = 0.0
    for go, jump, dock in legs:
        origin = cur
        if go is not None:
            hops = [HOP_RE.match(p.strip()).group(1)
                    for p in go[len("GO: "):].split(" -> ")]
            assert len(hops) == 2 and m.by_name[hops[0]] == cur
            assert m.by_name[hops[1]] in m.adj[cur]
            origin = m.by_name[hops[1]]
        jm = JUMP_RE.match(jump)
        assert jm, jump
        target = m.by_name[jm.group(2)]
        assert m.jumpable(target), jump
        real = m.dist(origin, target)
        assert abs(real - float(jm.group(1))) <= 0.0051, (jump, real)
        assert real <= rng + 1e-9, (jump, real)
        assert int(jm.group(3).replace(",", "")) == \
            math.ceil(real * fuel / 1000 - 1e-9)
        assert m.station_sys[dock] == target, (dock, jump)
        total += real
        total_iso += real * fuel
        cur = target
    entrance = cur
    # Entrance: the last jump target, non-HS, docked then gated out of.
    assert not m.is_hs(entrance)
    if entry_station is not None:
        assert legs[-1][2] == entry_station, legs[-1]
    names = [n for n, _ in chain]
    for n, s in chain:
        assert n in m.by_name, n
        assert s in m.sec_texts(m.by_name[n]), (n, s)
    assert m.by_name[names[0]] == entrance, (names, entrance)
    assert m.by_name[names[-1]] == m.station_sys[end], names
    for a, b in zip(names, names[1:]):
        assert m.by_name[b] in m.adj[m.by_name[a]], ("not gate-connected",
                                                      a, b)
    for n in names[1:]:
        assert m.is_hs(m.by_name[n]), ("gates may only cross high sec", n)
    if gates is not None:
        assert len(names) - 1 == gates, names
    assert out[-1] == f"  Total LY: {total:.2f}"
    assert out[-3] == \
        f"  Isotopes Used: {math.ceil(total_iso / 1000 - 1e-9):,}K"
    return legs, names


# ---------------------------------------------------------------------------
# Exact single-jump trip: Lamaa -> Osoggur (entrance Amamake, 1 gate)
# ---------------------------------------------------------------------------

def test_high_sec_destination_exact_output(sde_map):
    proc = plan(LAMAA, OSOGGUR)
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    d = sde_map.dist(sde_map.by_name["Lamaa"], sde_map.by_name["Amamake"])
    assert len(out) == 13, out
    assert out[:4] == [
        f"START: {LAMAA}",
        "UNDOCK",
        f"JUMP {d:.2f} LY: Amamake ({math.ceil(d * 10 - 1e-9):,}K isotopes)",
        f"DOCK: {AMAMAKE_ENTRY}",
    ]
    assert out[4] == "UNDOCK"
    assert re.fullmatch(r"GO: Amamake ?\(0\.4\) -> Osoggur ?\(0\.5\)",
                        out[5]), out[5]
    eff = d * 0.1
    cd = math.ceil(1 + eff - 1e-9)
    fat = math.ceil(10 * (1 + eff) - 1e-9)
    assert out[6:] == [
        f"DOCK: {OSOGGUR}",
        "SUMMARY:",
        f"  End Cooldown: {cd // 60:02d}:{cd % 60:02d}",
        f"  End Fatigue: {fat // 60:02d}:{fat % 60:02d}",
        f"  Isotopes Used: {math.ceil(d * 10 - 1e-9):,}K",
        "  Time Waiting: 00:00",
        f"  Total LY: {d:.2f}",
    ]


def test_high_sec_destination_route_valid(sde_map):
    proc = plan(LAMAA, OSOGGUR)
    assert proc.returncode == 0, proc.stderr
    check_hs_route(sde_map, LAMAA, OSOGGUR, lines(proc),
                   entry_station=AMAMAKE_ENTRY, gates=1)


# ---------------------------------------------------------------------------
# --max-extra-gates / -gates
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("extra", [
    (), ("--max-extra-gates", "0"), ("-gates", "0"),
    ("--max-extra-gates", "2"), ("-gates", "2"),
], ids=["default", "long0", "short0", "long2", "short2"])
def test_extra_gates_too_small_keeps_nearest_entrance(sde_map, extra):
    # Bosboger has a much closer station->gate distance but needs 4 HS
    # gates vs 1 from Amamake, so up to 2 extra gates is not enough.
    proc = plan(LAMAA, OSOGGUR, *extra)
    assert proc.returncode == 0, proc.stderr
    check_hs_route(sde_map, LAMAA, OSOGGUR, lines(proc),
                   entry_station=AMAMAKE_ENTRY, gates=1)


@pytest.mark.parametrize("flag", ["--max-extra-gates", "-gates"])
@pytest.mark.parametrize("value", ["3", "5"])
def test_extra_gates_widens_entrance_pool_ranked_by_jumps_then_ly(
        sde_map, flag, value):
    # QA round 1 team decision: within min+extra HS gates, rank by
    # jumps > waiting > LY; gate distance only picks the station.  Olfeim
    # (4 gates, 5.4007 LY) beats Amamake (1 gate, 5.4036 LY) on total LY.
    proc = plan(LAMAA, OSOGGUR, flag, value)
    assert proc.returncode == 0, proc.stderr
    legs, names = check_hs_route(sde_map, LAMAA, OSOGGUR, lines(proc),
                                 gates=4)
    assert len(legs) == 1
    assert names[0] == "Olfeim"


def test_jita_default_uses_fewest_high_sec_gates(sde_map):
    proc = plan(TURNUR, JITA)
    assert proc.returncode == 0, proc.stderr
    legs, names = check_hs_route(sde_map, TURNUR, JITA, lines(proc),
                                 entry_station=IGNOITTON_ENTRY, gates=3)
    assert len(legs) == 1
    assert names[:2] == ["Ignoitton", "Iyen-Oursta"]


def test_jita_one_extra_gate_still_prefers_fewest_jumps_then_ly(sde_map):
    # QA round 1 team decision: Ahbazon's station is closer to its gate but
    # needs more jumps; among 1-jump entrances within 4 gates Ignoitton
    # (6.47 LY) beats Carrou (6.55 LY).
    proc = plan(TURNUR, JITA, "-gates", "1")
    assert proc.returncode == 0, proc.stderr
    legs, names = check_hs_route(sde_map, TURNUR, JITA, lines(proc),
                                 entry_station=IGNOITTON_ENTRY, gates=3)
    assert len(legs) == 1
    assert names[:2] == ["Ignoitton", "Iyen-Oursta"]


def test_extra_gates_long_and_short_forms_identical():
    a = plan(TURNUR, JITA, "--max-extra-gates", "1")
    b = plan(TURNUR, JITA, "-gates", "1")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_extra_gates_does_not_change_non_high_sec_destination():
    a = plan(TURNUR, AHBAZON)
    b = plan(TURNUR, AHBAZON, "--max-extra-gates", "3")
    assert a.returncode == 0 and b.returncode == 0, (a.stderr, b.stderr)
    assert a.stdout == b.stdout
    assert "GO:" not in b.stdout


# ---------------------------------------------------------------------------
# Other combinations
# ---------------------------------------------------------------------------

def test_high_sec_start_and_end(sde_map):
    proc = plan(JITA, OSOGGUR)
    assert proc.returncode == 0, proc.stderr
    check_hs_route(sde_map, JITA, OSOGGUR, lines(proc),
                   entry_station=AMAMAKE_ENTRY, gates=1)


def test_high_sec_destination_with_range_and_fuel(sde_map):
    proc = plan(TURNUR, JITA, "--range", "7", "--fuel", "1000")
    assert proc.returncode == 0, proc.stderr
    check_hs_route(sde_map, TURNUR, JITA, lines(proc), rng=7, fuel=1000,
                   entry_station=IGNOITTON_ENTRY, gates=3)


def test_high_sec_destination_with_cloak(sde_map):
    proc = plan(TURNUR, JITA, "--cloak")
    assert proc.returncode == 0, proc.stderr
    check_hs_route(sde_map, TURNUR, JITA, lines(proc),
                   entry_station=IGNOITTON_ENTRY, gates=3)


def test_high_sec_destination_is_deterministic():
    a = plan(TURNUR, JITA, "-gates", "1")
    b = plan(TURNUR, JITA, "-gates", "1")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


@pytest.mark.parametrize("end", [
    "Kino VII - Moon 13 - Perun Clade Porevitium Vault",
    "Zarzakh - Deathless Custodians - The Fulcrum",
])
def test_pochven_and_zarzakh_still_rejected(end):
    proc = plan(TURNUR, end, "-gates", "2")
    assert proc.returncode != 0, proc.stdout
    assert "SUMMARY:" not in proc.stdout
