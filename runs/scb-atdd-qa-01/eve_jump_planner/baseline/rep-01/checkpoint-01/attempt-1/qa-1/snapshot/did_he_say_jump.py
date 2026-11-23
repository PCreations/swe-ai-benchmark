#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque

LY_IN_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
ZARZAKH_REGION = 10001000
EPS = 1e-9
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0
LABEL_LIMIT = 50_000


class PlannerError(Exception):
    pass


def open_csv(sde, name):
    path = os.path.join(sde, name + ".bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", newline="", encoding="utf-8")
    plain = os.path.join(sde, name)
    if os.path.exists(plain):
        return open(plain, "r", newline="", encoding="utf-8")
    raise PlannerError(f"Missing SDE file: {path}")


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def load_systems(sde):
    systems = {}
    with open_csv(sde, "mapSolarSystems.csv") as f:
        for row in csv.DictReader(f):
            sid = to_int(row.get("solarSystemID"))
            if sid is None:
                continue
            x, y, z = (to_float(row.get(k)) or 0.0 for k in ("x", "y", "z"))
            systems[sid] = {
                "id": sid,
                "name": row.get("solarSystemName", ""),
                "region": to_int(row.get("regionID")),
                "security": to_float(row.get("security")) or 0.0,
                # Convert positions to LY in double precision.
                "pos": (x / LY_IN_METERS, y / LY_IN_METERS, z / LY_IN_METERS),
            }
    return systems


def load_stations(sde):
    stations = {}
    with open_csv(sde, "staStations.csv") as f:
        for row in csv.DictReader(f):
            name = row.get("stationName")
            sid = to_int(row.get("solarSystemID"))
            if not name or sid is None:
                continue
            stations.setdefault(name, sid)
    return stations


def rounded_security(sec):
    # Round half up to one decimal.
    return math.floor(sec * 10 + 0.5 + 1e-9) / 10


def is_valid_destination(system):
    region = system["region"]
    if region is None:
        return False
    if region == POCHVEN_REGION:
        return False
    if system["id"] == ZARZAKH_SYSTEM or region == ZARZAKH_REGION:
        return False
    # Only known-space regions (wormholes / abyssal / void are not reachable).
    if region >= 11000000:
        return False
    if rounded_security(system["security"]) >= 0.5:
        return False
    return True


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


class Grid:
    def __init__(self, ids, systems, cell):
        self.cell = cell
        self.systems = systems
        self.cells = {}
        for sid in ids:
            self.cells.setdefault(self._key(systems[sid]["pos"]), []).append(sid)

    def _key(self, p):
        c = self.cell
        return (math.floor(p[0] / c), math.floor(p[1] / c), math.floor(p[2] / c))

    def neighbors(self, sid, rng):
        p = self.systems[sid]["pos"]
        kx, ky, kz = self._key(p)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for o in self.cells.get((kx + dx, ky + dy, kz + dz), ()):
                        if o == sid:
                            continue
                        d = dist(p, self.systems[o]["pos"])
                        if d <= rng:
                            out.append((o, d))
        return out


def jump_state(tf, tc, eff):
    """Return (wait, fatigue, cooldown) for a jump of effective distance eff.

    tf/tc are the values left by the previous jump. Any remaining cooldown is
    waited out first (fatigue decays meanwhile); the new fatigue is computed
    from the decayed fatigue, the new cooldown from the pre-jump fatigue tf."""
    if tf <= 0 and tc <= 0:
        return 0.0, min(10.0 * (1.0 + eff), MAX_FATIGUE), min(1.0 + eff, MAX_COOLDOWN)
    wait = max(tc, 0.0)
    decayed = max(tf - wait, 0.0)
    new_tf = max(decayed, 10.0) * (1.0 + eff)
    new_tc = tf / 10.0
    new_tf = max(0.0, min(new_tf, MAX_FATIGUE))
    new_tc = max(0.0, min(new_tc, MAX_COOLDOWN))
    return wait, new_tf, new_tc


def bfs(source, adj_fn):
    d = {source: 0}
    q = deque([source])
    while q:
        u = q.popleft()
        for v, _ in adj_fn(u):
            if v not in d:
                d[v] = d[u] + 1
                q.append(v)
    return d


def prune(labels, use_monotone):
    """labels: list of (wait, ly, names, tf, tc, path, lys).

    Keep non-dominated labels. Dominance requires <= in wait (incl. pending
    cooldown), LY and name sequence, and equal post-wait fatigue (or <= when
    use_monotone, used only when the label set explodes)."""
    def key(l):
        wait, ly, names, tf, tc = l[0], l[1], l[2], l[3], l[4]
        return (round(wait + tc, 9), round(ly, 9), names,
                (round(max(tf - tc, 0.0), 9), round(tf, 9)))

    keyed = sorted(((key(l), l) for l in labels), key=lambda kl: kl[0])
    kept = []
    fronts = {}
    for k, l in keyed:
        wait, ly, names, tf = k
        if use_monotone:
            front = fronts.setdefault(None, [])
            if any(fw <= wait and fly <= ly and fnames <= names
                   and ftf[0] <= tf[0] and ftf[1] <= tf[1]
                   for fw, fly, fnames, ftf in front):
                continue
        else:
            front = fronts.setdefault(tf, [])
            if any(fw <= wait and fly <= ly and fnames <= names
                   for fw, fly, fnames, _ in front):
                continue
        front.append(k)
        kept.append(l)
    return kept


def plan(args):
    if not (5 <= args.range <= 10):
        raise PlannerError("--range must be an int in [5, 10]")
    if not (1 <= args.fuel <= 10000):
        raise PlannerError("--fuel must be in [1, 10000]")
    if not (0 <= args.reduction <= 100):
        raise PlannerError("--reduction must be an int in [0, 100]")
    if not os.path.isdir(args.sde):
        raise PlannerError(f"SDE directory not found: {args.sde}")

    systems = load_systems(args.sde)
    stations = load_stations(args.sde)

    if args.start not in stations:
        raise PlannerError(f"Unknown start station: {args.start}")
    if args.end not in stations:
        raise PlannerError(f"Unknown end station: {args.end}")
    start_sys = stations[args.start]
    end_sys = stations[args.end]
    if start_sys not in systems or end_sys not in systems:
        raise PlannerError("Station system not found in SDE")
    if not is_valid_destination(systems[end_sys]):
        raise PlannerError(f"Invalid end station (high sec/pochven/zarzakh): {args.end}")

    sys_stations = {}
    for name, sid in stations.items():
        sys_stations.setdefault(sid, []).append(name)
    for v in sys_stations.values():
        v.sort()

    nodes = {sid for sid in sys_stations
             if sid in systems and is_valid_destination(systems[sid])}
    rng = float(args.range)
    grid = Grid(nodes, systems, rng)
    adj_cache = {}

    def adj(u):
        if u not in adj_cache:
            adj_cache[u] = grid.neighbors(u, rng)
        return adj_cache[u]

    factor = (100 - args.reduction) / 100.0

    if start_sys == end_sys:
        return systems, sys_stations, [], factor

    ds = bfs(start_sys, adj)
    if end_sys not in ds:
        raise PlannerError("No route found")
    de = bfs(end_sys, adj)
    K = ds[end_sys]
    # Layered label search over the shortest-hop DAG.
    labels = {start_sys: [(0.0, 0.0, (), 0.0, 0.0, (start_sys,), ())]}
    for k in range(K):
        nxt = {}
        for u, lst in labels.items():
            for v, d in adj(u):
                if ds.get(v) != k + 1 or de.get(v) != K - k - 1:
                    continue
                eff = factor * d
                vname = systems[v]["name"]
                for wait, ly, names, tf, tc, path, lys in lst:
                    w, ntf, ntc = jump_state(tf, tc, eff)
                    nxt.setdefault(v, []).append(
                        (wait + w, ly + d, names + (vname,), ntf, ntc, path + (v,), lys + (d,)))
        if k == K - 1:
            labels = nxt
            break
        monotone = sum(len(l) for l in nxt.values()) > LABEL_LIMIT
        labels = {v: prune(lst, monotone) for v, lst in nxt.items()}
    best = min(labels[end_sys], key=lambda l: (ceil_eps(l[0]), round(l[1], 9), l[2]))
    return systems, sys_stations, list(zip(best[5][1:], best[6])), factor


def ceil_eps(x):
    return int(math.ceil(x - EPS))


def fmt_time(minutes):
    m = max(0, ceil_eps(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


def main(argv=None):
    p = argparse.ArgumentParser(description="Jump Freighter route planner")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    args = p.parse_args(argv)

    try:
        systems, sys_stations, hops, factor = plan(args)
    except PlannerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    out = [f"START: {args.start}"]
    tf = tc = 0.0
    waited = 0.0
    total_ly = 0.0
    total_iso = 0.0
    for i, (sid, d) in enumerate(hops):
        w, tf, tc = jump_state(tf, tc, factor * d)
        waited += w
        iso = args.fuel * d
        total_iso += iso
        total_ly += d
        dock = args.end if i == len(hops) - 1 else sys_stations[sid][0]
        out.append("UNDOCK")
        out.append(f"JUMP {d:.2f} LY: {systems[sid]['name']} ({ceil_eps(iso / 1000)}K isotopes)")
        out.append(f"DOCK: {dock}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(tc)}")
    out.append(f"  End Fatigue: {fmt_time(tf)}")
    out.append(f"  Isotopes Used: {ceil_eps(total_iso / 1000):,}K")
    out.append(f"  Time Waiting: {fmt_time(waited)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
