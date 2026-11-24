#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from collections import deque

LY_M = 9460730472580800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
FATIGUE_CAP = 300.0
COOLDOWN_CAP = 30.0
EPS = 1e-9


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def read_csv(sde, name):
    candidates = [name + ".csv.bz2", name + ".csv"]
    for c in candidates:
        p = os.path.join(sde, c)
        if os.path.isfile(p):
            if p.endswith(".bz2"):
                with bz2.open(p, "rt", encoding="utf-8", newline="") as fh:
                    return list(csv.DictReader(fh))
            with open(p, "r", encoding="utf-8", newline="") as fh:
                return list(csv.DictReader(fh))
    fail(f"missing SDE file {name} in {sde}")


def to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def round_sec(sec):
    # Round half up to one decimal place (EVE style display security).
    return math.floor(sec * 10 + 0.5 + 1e-12) / 10


class System:
    __slots__ = ("id", "name", "region", "sec", "x", "y", "z", "stations")

    def __init__(self, sid, name, region, sec, x, y, z):
        self.id = sid
        self.name = name
        self.region = region
        self.sec = sec
        self.x, self.y, self.z = x, y, z
        self.stations = []

    def is_valid_destination(self):
        if self.region is None or self.region >= 11000000:
            return False
        if self.region == POCHVEN_REGION or self.id == ZARZAKH_SYSTEM:
            return False
        if self.sec is None or round_sec(self.sec) >= 0.5:
            return False
        return True


def load(sde):
    systems = {}
    for r in read_csv(sde, "mapSolarSystems"):
        sid = to_int(r.get("solarSystemID"))
        if sid is None:
            continue
        systems[sid] = System(
            sid,
            r.get("solarSystemName", ""),
            to_int(r.get("regionID")),
            to_float(r.get("security")),
            float(r["x"]) / LY_M,
            float(r["y"]) / LY_M,
            float(r["z"]) / LY_M,
        )
    stations = {}
    for r in read_csv(sde, "staStations"):
        sid = to_int(r.get("solarSystemID"))
        name = r.get("stationName")
        if sid is None or not name or sid not in systems:
            continue
        stations[name] = sid
        systems[sid].stations.append(name)
    for s in systems.values():
        s.stations.sort()
    return systems, stations


def load_gates(sde, systems):
    """Return dict: system id -> sorted list of gate-connected system ids."""
    gates = {}
    for r in read_csv(sde, "mapSolarSystemJumps"):
        a = to_int(r.get("fromSolarSystemID"))
        b = to_int(r.get("toSolarSystemID"))
        if a is None or b is None or a == b or a not in systems or b not in systems:
            continue
        gates.setdefault(a, set()).add(b)
        gates.setdefault(b, set()).add(a)
    return {k: sorted(v) for k, v in gates.items()}


def fmt_sec(sec):
    raw = sec if sec is not None else 0.0
    v = round_sec(raw)
    if abs(v) < 1e-9:
        # Keep the sign for negative security that rounds to zero, so a
        # null-sec system is not mistaken for a 0.0 system.
        return "-0.0" if raw < 0 else "0.0"
    return f"{v:.1f}"


def dist(a, b):
    dx = a.x - b.x
    dy = a.y - b.y
    dz = a.z - b.z
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def build_neighbors(nodes, max_range, origins=None):
    """Return adjacency dict: origin system id -> list of (node id, distance).

    When ``origins`` is None the origins are the nodes themselves."""
    if origins is not None:
        import numpy as np
        adj = {o.id: [] for o in origins}
        if not nodes:
            return adj
        pos = np.array([[n.x, n.y, n.z] for n in nodes], dtype=np.float64)
        for o in origins:
            d = np.sqrt(((pos - np.array([o.x, o.y, o.z])) ** 2).sum(axis=1))
            for j in np.nonzero(d <= max_range)[0]:
                m = nodes[j]
                if m.id != o.id:
                    adj[o.id].append((m.id, dist(o, m)))
        return adj
    try:
        import numpy as np
    except ImportError:  # pragma: no cover
        np = None
    adj = {n.id: [] for n in nodes}
    if np is not None and len(nodes) > 1:
        pos = np.array([[n.x, n.y, n.z] for n in nodes], dtype=np.float64)
        for i, n in enumerate(nodes):
            d = np.sqrt(((pos - pos[i]) ** 2).sum(axis=1))
            idx = np.nonzero(d <= max_range)[0]
            for j in idx:
                if j != i:
                    m = nodes[j]
                    adj[n.id].append((m.id, dist(n, m)))
    else:
        for i, n in enumerate(nodes):
            for m in nodes[i + 1:]:
                d = dist(n, m)
                if d <= max_range:
                    adj[n.id].append((m.id, d))
                    adj[m.id].append((n.id, d))
    return adj


def jump_state(tf, tc, d, reduction):
    """Apply waiting and a jump. Returns (wait, new_tf, new_tc)."""
    wait = 0.0
    if tc > 0:
        wait = tc
        tf = max(0.0, tf - tc)
        tc = 0.0
    eff = d * (1.0 - reduction / 100.0)
    if tf <= 0 and tc <= 0:
        new_tf = 10.0 * (1.0 + eff)
        new_tc = 1.0 + eff
    else:
        new_tf = max(tf, 10.0) * (1.0 + eff)
        new_tc = tf / 10.0
    new_tf = max(0.0, min(new_tf, FATIGUE_CAP))
    new_tc = max(0.0, min(new_tc, COOLDOWN_CAP))
    return wait, new_tf, new_tc


def cloak_adjacency(systems, nodes, max_range, gates):
    """Adjacency where each leg may begin with one gate. Entries are
    (target id, distance, gate system id or None); for every target only the
    best option is kept (shortest jump, direct preferred, then gate name)."""
    direct = build_neighbors(nodes, max_range)
    gate_ids = set()
    for n in nodes:
        gate_ids.update(gates.get(n.id, ()))
    origins = [systems[g] for g in sorted(gate_ids)]
    via = build_neighbors(nodes, max_range, origins)
    adj = {}
    for n in nodes:
        best = {}
        for v, d in direct[n.id]:
            best[v] = (round(d, 9), 0, "", d, None)
        for g in gates.get(n.id, ()):
            gname = systems[g].name
            for v, d in via[g]:
                if v == n.id:
                    continue
                key = (round(d, 9), 1, gname, d, g)
                cur = best.get(v)
                if cur is None or key[:3] < cur[:3]:
                    best[v] = key
        adj[n.id] = [(v, k[3], k[4]) for v, k in best.items()]
    return adj


def plan(systems, start_sys, end_sys, max_range, reduction, gates=None):
    nodes = [s for s in systems.values() if s.stations and s.is_valid_destination()]
    if start_sys not in nodes:
        nodes.append(start_sys)
    if gates is None:
        adj = {k: [(v, d, None) for v, d in lst]
               for k, lst in build_neighbors(nodes, max_range).items()}
    else:
        adj = cloak_adjacency(systems, nodes, max_range, gates)
    radj = {k: [] for k in adj}
    for u, lst in adj.items():
        for v, _, _ in lst:
            radj[v].append(u)

    # BFS backwards from end to get hop counts to end.
    hops = {end_sys.id: 0}
    q = deque([end_sys.id])
    while q:
        u = q.popleft()
        for v in radj[u]:
            if v not in hops:
                hops[v] = hops[u] + 1
                q.append(v)
    if start_sys.id not in hops:
        return None
    total = hops[start_sys.id]

    # Layered search along shortest-hop edges. Among the minimum-jump routes
    # the shortest total distance wins, then the least actual (unrounded)
    # waiting time, then the lexicographic order of the systems visited.
    # label: (wait, ly, tf, tc, path_names, path_ids, dists, gates_used)
    labels = {start_sys.id: (0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())}
    for step in range(total):
        nxt = {}
        for u, (w, ly, tf, tc, names, ids, ds, gs) in labels.items():
            for v, d, g in adj[u]:
                if v == start_sys.id or hops.get(v) != total - step - 1:
                    continue
                dw, ntf, ntc = jump_state(tf, tc, d, reduction)
                lab = (w + dw, ly + d, ntf, ntc, names + (systems[v].name,), ids + (v,),
                       ds + (d,), gs + (g,))
                cur = nxt.get(v)
                if cur is None or label_key(lab) < label_key(cur):
                    nxt[v] = lab
        labels = nxt
    return labels.get(end_sys.id)


def label_key(lab):
    ngates = sum(1 for g in lab[7] if g is not None)
    return (round(lab[1], 9), round(lab[0], 9), ngates, lab[4])


def ceil_eps(x):
    return int(math.ceil(round(x, 6)))


def fmt_time(minutes):
    m = max(0, ceil_eps(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


def main():
    ap = argparse.ArgumentParser(description="Jump Freighter route planner")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--sde", required=True)
    ap.add_argument("--range", type=int, default=10)
    ap.add_argument("--fuel", type=int, default=10000)
    ap.add_argument("--reduction", type=int, default=90)
    ap.add_argument("--cloak", action="store_true",
                    help="allow taking one gate after each undock before jumping")
    args = ap.parse_args()

    if not 5 <= args.range <= 10:
        fail("--range must be an integer in [5, 10]")
    if not 1 <= args.fuel <= 10000:
        fail("--fuel must be an integer in [1, 10000]")
    if not 0 <= args.reduction <= 100:
        fail("--reduction must be an integer in [0, 100]")
    if not os.path.isdir(args.sde):
        fail(f"SDE directory not found: {args.sde}")

    systems, stations = load(args.sde)
    if args.start not in stations:
        fail(f"unknown start station: {args.start}")
    if args.end not in stations:
        fail(f"unknown end station: {args.end}")
    start_sys = systems[stations[args.start]]
    end_sys = systems[stations[args.end]]
    if not end_sys.is_valid_destination():
        fail(f"end station is not in a valid jump destination system: {args.end}")

    out = [f"START: {args.start}"]
    if start_sys.id == end_sys.id:
        best = (0.0, 0.0, 0.0, 0.0, (), (start_sys.id,), (), ())
    else:
        # Route choice always uses the default 90% reduction; --reduction only
        # changes the reported fatigue, cooldown and waiting figures.
        gates = load_gates(args.sde, systems) if args.cloak else None
        best = plan(systems, start_sys, end_sys, args.range, 90, gates)
        if best is None:
            fail("no route found")

    ids = best[5]
    ds = best[6]
    gs = best[7]
    tf = tc = 0.0
    total_wait = 0.0
    total_ly = 0.0
    for i, d in enumerate(ds):
        sysobj = systems[ids[i + 1]]
        w, tf, tc = jump_state(tf, tc, d, args.reduction)
        total_wait += w
        total_ly += d
        iso_k = ceil_eps(args.fuel * d / 1000.0)
        out.append("UNDOCK")
        if gs[i] is not None:
            a = systems[ids[i]]
            b = systems[gs[i]]
            out.append(f"GO: {a.name} ({fmt_sec(a.sec)}) -> {b.name} ({fmt_sec(b.sec)})")
        out.append(f"JUMP {d:.2f} LY: {sysobj.name} ({iso_k:,}K isotopes)")
        station = args.end if i == len(ds) - 1 else sysobj.stations[0]
        out.append(f"DOCK: {station}")
    if not ds:
        out.append(f"DOCK: {args.end}")
    total_iso_k = ceil_eps(args.fuel * total_ly / 1000.0)
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(tc)}")
    out.append(f"  End Fatigue: {fmt_time(tf)}")
    out.append(f"  Isotopes Used: {total_iso_k:,}K")
    out.append(f"  Time Waiting: {fmt_time(total_wait)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
