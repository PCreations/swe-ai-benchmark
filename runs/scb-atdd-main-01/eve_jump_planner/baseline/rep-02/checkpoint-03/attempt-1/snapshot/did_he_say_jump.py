#!/usr/bin/env python3
"""Jump Freighter route planner."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys
from collections import deque

LY_M = 9460730472580800.0
POCHVEN_REGION = 10000070
ZARZAKH_ID = 30100000
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0
EPS = 1e-9


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde, name):
    for cand in (name + ".bz2", name):
        p = os.path.join(sde, cand)
        if os.path.exists(p):
            if p.endswith(".bz2"):
                return bz2.open(p, "rt", encoding="utf-8", newline="")
            return open(p, "r", encoding="utf-8", newline="")
    fail(f"missing SDE file {name}")


def round_sec(sec):
    return math.floor(sec * 10 + 0.5) / 10


def load(sde):
    systems = {}
    with open_csv(sde, "mapSolarSystems.csv") as f:
        for r in csv.DictReader(f):
            try:
                sid = int(r["solarSystemID"])
                sec = float(r["security"])
                systems[sid] = {
                    "name": r["solarSystemName"],
                    "region": int(r["regionID"]),
                    "pos": (float(r["x"]) / LY_M, float(r["y"]) / LY_M,
                            float(r["z"]) / LY_M),
                    "sec": sec,
                }
            except (ValueError, KeyError):
                continue
    stations = {}
    sys_stations = {}
    STATION_POS.clear()
    with open_csv(sde, "staStations.csv") as f:
        for r in csv.DictReader(f):
            try:
                sid = int(r["solarSystemID"])
            except (ValueError, KeyError):
                continue
            name = r["stationName"]
            stations[name] = sid
            try:
                STATION_POS[name] = (float(r["x"]), float(r["y"]), float(r["z"]))
            except (ValueError, KeyError):
                pass
            sys_stations.setdefault(sid, []).append(name)
    return systems, stations, sys_stations


STATION_POS = {}


def load_stargates(sde, systems):
    """Return {(from_sys, to_sys): (x, y, z)} of stargate positions (meters)."""
    name_to_id = {}
    for sid, info in systems.items():
        name_to_id.setdefault(info["name"], sid)
    res = {}
    f = open_csv(sde, "mapDenormalize.csv")
    with f:
        header = next(csv.reader([f.readline()]))
        idx = {h.strip(): i for i, h in enumerate(header)}
        gi = idx.get("groupID")
        if gi is None:
            return res
        for line in f:
            parts = line.split(",", gi + 1)
            if len(parts) <= gi or parts[gi] != "10":
                continue
            try:
                r = next(csv.reader([line]))
                a = int(r[idx["solarSystemID"]])
                nm = r[idx["itemName"]]
                pos = (float(r[idx["x"]]), float(r[idx["y"]]), float(r[idx["z"]]))
            except (ValueError, KeyError, IndexError, StopIteration):
                continue
            if not (nm.startswith("Stargate (") and nm.endswith(")")):
                continue
            b = name_to_id.get(nm[len("Stargate ("):-1])
            if b is None:
                continue
            res[(a, b)] = pos
    return res


def is_highsec(sysinfo):
    return round_sec(sysinfo["sec"]) >= 0.5


def load_gates(sde, systems):
    gates = {}
    with open_csv(sde, "mapSolarSystemJumps.csv") as f:
        for r in csv.DictReader(f):
            try:
                a = int(r["fromSolarSystemID"])
                b = int(r["toSolarSystemID"])
            except (ValueError, KeyError):
                continue
            if a == b or a not in systems or b not in systems:
                continue
            gates.setdefault(a, set()).add(b)
            gates.setdefault(b, set()).add(a)
    return gates


def is_valid_dest(sysinfo, sid):
    if sid == ZARZAKH_ID or sysinfo["name"] == "Zarzakh":
        return False
    if sysinfo["region"] == POCHVEN_REGION:
        return False
    if sysinfo["region"] >= 11000000:  # wormhole space
        return False
    if round_sec(sysinfo["sec"]) >= 0.5:
        return False
    return True


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def apply_jump(tf, tc, d, reduction):
    eff = d * (1.0 - reduction / 100.0)
    if tf <= 0 and tc <= 0:
        ntf = 10.0 * (1.0 + eff)
        ntc = 1.0 + eff
    else:
        ntf = max(tf, 10.0) * (1.0 + eff)
        ntc = tf / 10.0
    ntf = min(max(ntf, 0.0), MAX_FATIGUE)
    ntc = min(max(ntc, 0.0), MAX_COOLDOWN)
    return ntf, ntc


def ceil_minutes(m):
    v = math.ceil(m - EPS) if m > 0 else 0
    return max(v, 0)


def fmt_hm(m):
    v = ceil_minutes(m)
    return f"{v // 60:02d}:{v % 60:02d}"


def plan(systems, start_sys, end_sys, nodes, rng, gates=None, full=False,
         reach_out=None):
    """Return best path as list of system ids (or (path, label) if full)."""
    if start_sys == end_sys:
        return ([start_sys], (0.0, 0.0, 0.0, 0.0, ())) if full else [start_sys]
    pos = {s: systems[s]["pos"] for s in nodes | {start_sys}}
    grid = {}
    for t in nodes:
        p = pos[t]
        key = (math.floor(p[0] / rng), math.floor(p[1] / rng), math.floor(p[2] / rng))
        grid.setdefault(key, []).append(t)
    neigh_cache = {}

    def neighbors(s):
        if s not in neigh_cache:
            origins = [s]
            if gates is not None:
                origins += sorted(gates.get(s, ()),
                                  key=lambda o: (systems[o]["name"], o))
            best = {}
            for o in origins:
                p = systems[o]["pos"]
                cx, cy, cz = (math.floor(p[0] / rng), math.floor(p[1] / rng),
                              math.floor(p[2] / rng))
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            for t in grid.get((cx + dx, cy + dy, cz + dz), ()):
                                if t == s or t == o:
                                    continue
                                d = dist(p, pos[t])
                                if d <= rng and (t not in best or d < best[t] - EPS):
                                    best[t] = d
            neigh_cache[s] = list(best.items())
        return neigh_cache[s]

    # BFS from start
    ds = {start_sys: 0}
    q = deque([start_sys])
    while q:
        s = q.popleft()
        if s == end_sys:
            break
        for t, _ in neighbors(s):
            if t not in ds:
                ds[t] = ds[s] + 1
                q.append(t)
    if reach_out is not None:
        reach_out.update(ds)
    if end_sys not in ds:
        return None
    K = ds[end_sys]
    # Reverse BFS from end over explored edges (graph may be asymmetric).
    rev = {}
    for s in list(neigh_cache):
        for t, _ in neigh_cache[s]:
            rev.setdefault(t, []).append(s)
    de = {end_sys: 0}
    q = deque([end_sys])
    while q:
        s = q.popleft()
        if de[s] >= K:
            continue
        for t in rev.get(s, ()):
            if t not in de:
                de[t] = de[s] + 1
                q.append(t)
    # Start may not be a node (e.g. highsec); its neighbors computed from pos.
    # Layered DAG: node at layer i must have ds==i and de==K-i.
    # labels: per node list of (wait, tf, tc, ly, names, path)
    labels = {start_sys: [(0.0, 0.0, 0.0, 0.0, (), (start_sys,))]}
    layer = [start_sys]
    for i in range(K):
        nxt = {}
        for s in layer:
            for t, d in neighbors(s):
                if ds.get(t) != i + 1 or de.get(t) != K - i - 1:
                    continue
                for (w, tf, tc, ly, names, path) in labels[s]:
                    # wait for cooldown before jumping
                    w2 = w + tc
                    tf_pre = max(tf - tc, 0.0)
                    ntf, ntc = apply_jump(tf_pre, 0.0, d, REDUCTION[0])
                    lab = (w2, ntf, ntc, ly + d, names + (systems[t]["name"],),
                           path + (t,))
                    nxt.setdefault(t, []).append(lab)
        layer = list(nxt.keys())
        for t in layer:
            labels[t] = prune(nxt[t])
    best = min(labels[end_sys], key=lambda l: (ceil_minutes(l[0]), l[3], l[4]))
    if full:
        return list(best[5]), best
    return list(best[5])


def best_leg(systems, a, b, gates):
    """Return (distance, via) for leg a->b; via is the gate system or None."""
    pb = systems[b]["pos"]
    bd, via = dist(systems[a]["pos"], pb), None
    if gates is not None:
        for o in sorted(gates.get(a, ()), key=lambda o: (systems[o]["name"], o)):
            if o == b:
                continue
            d = dist(systems[o]["pos"], pb)
            if d < bd - EPS:
                bd, via = d, o
    return bd, via


def fmt_sec(sec):
    v = round_sec(sec)
    if v == 0:
        v = 0.0
    return f"{v:.1f}"


def prune(labs):
    labs.sort(key=lambda l: (ceil_minutes(l[0]), l[3], l[4], l[0], l[1], l[2]))
    kept = []
    for l in labs:
        dominated = False
        for k in kept:
            if (k[0] <= l[0] + EPS and k[1] <= l[1] + EPS and k[2] <= l[2] + EPS
                    and k[3] <= l[3] + EPS):
                dominated = True
                break
        if not dominated:
            kept.append(l)
    return kept


REDUCTION = [90]


def plan_highsec(args, systems, sys_stations, nodes, all_gates, gates,
                 start_sys, end_sys):
    """Plan a route to a highsec destination.

    Returns (jump_path, entry_station, hs_route) or (None, None, None).
    """
    rng = float(args.range)
    # BFS through highsec systems only, from the destination.
    hsdist = {end_sys: 0}
    q = deque([end_sys])
    while q:
        s = q.popleft()
        for t in all_gates.get(s, ()):
            if t not in hsdist and is_highsec(systems[t]):
                hsdist[t] = hsdist[s] + 1
                q.append(t)

    def hs_path(h):
        route = [h]
        while route[-1] != end_sys:
            cur = route[-1]
            nxt = [t for t in all_gates.get(cur, ())
                   if hsdist.get(t) == hsdist[cur] - 1]
            nxt.sort(key=lambda t: (systems[t]["name"], t))
            route.append(nxt[0])
        return route

    stargates = None
    cands = []  # (gate_dist, hs_gates, entry_sys, hs_sys, station)
    for e in nodes:
        hs_neigh = [h for h in all_gates.get(e, ()) if h in hsdist]
        if not hs_neigh:
            continue
        if stargates is None:
            stargates = load_stargates(args.sde, systems)
        for h in hs_neigh:
            gpos = stargates.get((e, h))
            best = None
            for st in sys_stations.get(e, ()):
                spos = STATION_POS.get(st)
                if spos is None or gpos is None:
                    d = float("inf")
                else:
                    d = dist(spos, gpos)
                k = (d, st)
                if best is None or k < best:
                    best = k
            if best is None:
                continue
            cands.append((best[0], hsdist[h] + 1, e, h, best[1]))
    if not cands:
        return None, None, None

    reach = {}
    plan(systems, start_sys, -1, nodes, rng, gates, reach_out=reach)
    reach[start_sys] = 0
    cands = [c for c in cands if c[2] in reach]
    if not cands:
        return None, None, None
    gmin = min(c[1] for c in cands)
    allowed = [c for c in cands if c[1] <= gmin + args.max_extra_gates]
    allowed.sort(key=lambda c: (c[0], c[1]))
    top = (allowed[0][0], allowed[0][1])
    group = [c for c in allowed if (c[0], c[1]) == top]
    best = None
    for (gd, hg, e, h, st) in group:
        res = plan(systems, start_sys, e, nodes, rng, gates, full=True)
        if res is None:
            continue
        path, lab = res
        route = [e] + hs_path(h)
        names = tuple(systems[x]["name"] for x in path[1:]) + \
            tuple(systems[x]["name"] for x in route)
        key = (len(path) - 1, ceil_minutes(lab[0]), lab[3], names)
        if best is None or key < best[0]:
            best = (key, path, st, route)
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--sde", required=True)
    ap.add_argument("--range", type=int, default=10)
    ap.add_argument("--fuel", type=int, default=10000)
    ap.add_argument("--reduction", type=int, default=90)
    ap.add_argument("--cloak", action="store_true")
    ap.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                    type=int, default=0)
    args = ap.parse_args()

    if not 5 <= args.range <= 10:
        fail("--range must be in [5,10]")
    if not 1 <= args.fuel <= 10000:
        fail("--fuel must be in [1,10000]")
    if not 0 <= args.reduction <= 100:
        fail("--reduction must be in [0,100]")
    if args.max_extra_gates < 0:
        fail("--max-extra-gates must be >= 0")
    if not os.path.isdir(args.sde):
        fail("SDE directory not found")
    REDUCTION[0] = args.reduction

    systems, stations, sys_stations = load(args.sde)
    if args.start not in stations:
        fail(f"start station '{args.start}' not found")
    if args.end not in stations:
        fail(f"end station '{args.end}' not found")
    start_sys = stations[args.start]
    end_sys = stations[args.end]
    if start_sys not in systems or end_sys not in systems:
        fail("station system not found")
    end_hs = is_highsec(systems[end_sys])
    if not end_hs and not is_valid_dest(systems[end_sys], end_sys):
        fail(f"end station '{args.end}' is not in a valid jump destination system")
    if end_hs and (systems[end_sys]["region"] == POCHVEN_REGION
                   or systems[end_sys]["region"] >= 11000000):
        fail(f"end station '{args.end}' is not in a valid jump destination system")

    nodes = {s for s in sys_stations if s in systems and is_valid_dest(systems[s], s)}
    all_gates = load_gates(args.sde, systems) if (args.cloak or end_hs) else None
    gates = all_gates if args.cloak else None
    hs_route = None
    entry_station = None
    if end_hs and start_sys != end_sys:
        path, entry_station, hs_route = plan_highsec(
            args, systems, sys_stations, nodes, all_gates, gates,
            start_sys, end_sys)
    else:
        path = plan(systems, start_sys, end_sys, nodes, float(args.range), gates)
    if path is None:
        fail("no route found")

    out = [f"START: {args.start}"]
    tf = tc = 0.0
    wait = 0.0
    total_ly = 0.0
    total_iso = 0
    for i in range(1, len(path)):
        a, b = path[i - 1], path[i]
        d, via = best_leg(systems, a, b, gates)
        if tc > 0:
            wait += tc
            tf = max(tf - tc, 0.0)
            tc = 0.0
        tf, tc = apply_jump(tf, tc, d, args.reduction)
        total_ly += d
        iso_k = math.ceil(d * args.fuel / 1000.0 - EPS)
        total_iso += iso_k
        if hs_route is not None and i == len(path) - 1:
            station = entry_station
        elif b == end_sys:
            station = args.end
        else:
            station = sorted(sys_stations[b])[0]
        out.append("UNDOCK")
        if via is not None:
            out.append(f"GO: {systems[a]['name']} ({fmt_sec(systems[a]['sec'])}) -> "
                       f"{systems[via]['name']} ({fmt_sec(systems[via]['sec'])})")
        out.append(f"JUMP {d:.2f} LY: {systems[b]['name']} ({iso_k:,}K isotopes)")
        out.append(f"DOCK: {station}")
    if hs_route is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{systems[x]['name']} ({fmt_sec(systems[x]['sec'])})" for x in hs_route))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_hm(tc)}")
    out.append(f"  End Fatigue: {fmt_hm(tf)}")
    out.append(f"  Isotopes Used: {total_iso:,}K")
    out.append(f"  Time Waiting: {fmt_hm(wait)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
