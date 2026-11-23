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


def load_gates(sde):
    gates = {}
    with open_csv(sde, "mapSolarSystemJumps.csv") as f:
        for row in csv.DictReader(f):
            a = to_int(row.get("fromSolarSystemID"))
            b = to_int(row.get("toSolarSystemID"))
            if a is None or b is None or a == b:
                continue
            gates.setdefault(a, set()).add(b)
            gates.setdefault(b, set()).add(a)
    return gates


def can_jump_from(system):
    region = system["region"]
    if region is None or region == POCHVEN_REGION or region == ZARZAKH_REGION:
        return False
    if system["id"] == ZARZAKH_SYSTEM:
        return False
    return True


def fmt_sec(sec):
    # Standard one-decimal rounding; slightly negative values keep their sign
    # (e.g. Doril -0.014 -> "-0.0"), as displayed in game.
    return f"{sec:.1f}"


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


def is_high_sec(system):
    return rounded_security(system["security"]) >= 0.5


def load_station_positions(sde, system_ids):
    out = {}
    with open_csv(sde, "staStations.csv") as f:
        for row in csv.DictReader(f):
            sid = to_int(row.get("solarSystemID"))
            name = row.get("stationName")
            if sid not in system_ids or not name or name in out:
                continue
            out[name] = tuple(to_float(row.get(k)) or 0.0 for k in ("x", "y", "z"))
    return out


def load_stargate_positions(sde, system_ids, systems):
    """Return {(system_id, destination_system_name): (x, y, z)}."""
    out = {}
    wanted = {str(s) for s in system_ids}
    with open_csv(sde, "mapDenormalize.csv") as f:
        reader = csv.reader(f)
        header = next(reader)
        col = {h: k for k, h in enumerate(header)}
        gi, si, ni = col["groupID"], col["solarSystemID"], col["itemName"]
        xi, yi, zi = col["x"], col["y"], col["z"]
        for row in reader:
            if row[gi] != "10" or row[si] not in wanted:
                continue
            name = row[ni]
            if name.startswith("Stargate (") and name.endswith(")"):
                dest = name[len("Stargate ("):-1]
            else:
                continue
            key = (int(row[si]), dest)
            if key not in out:
                out[key] = (to_float(row[xi]) or 0.0, to_float(row[yi]) or 0.0,
                            to_float(row[zi]) or 0.0)
    return out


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

    def neighbors(self, sid, rng, exclude=()):
        p = self.systems[sid]["pos"]
        kx, ky, kz = self._key(p)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for o in self.cells.get((kx + dx, ky + dy, kz + dz), ()):
                        if o == sid or o in exclude:
                            continue
                        d = dist(p, self.systems[o]["pos"])
                        if d <= rng:
                            out.append((o, d))
        return out


def jump_state(tf, tc, eff):
    """Return (wait, fatigue, cooldown) for a jump of effective distance eff.

    tf/tc are the values left by the previous jump. Any remaining cooldown is
    waited out first; then
      cooldown = max(fatigue / 10, 1 + eff)
      fatigue  = max(fatigue, 10) * (1 + eff)
    capped at 30 minutes / 5 hours respectively."""
    wait = max(tc, 0.0)
    # Fatigue is carried over as-is between jumps of a plan (no decay is
    # applied while waiting out the activation cooldown).
    cur = max(tf, 0.0)
    new_tf = max(cur, 10.0) * (1.0 + eff)
    new_tc = max(cur / 10.0, 1.0 + eff)
    new_tf = max(0.0, min(new_tf, MAX_FATIGUE))
    new_tc = max(0.0, min(new_tc, MAX_COOLDOWN))
    return wait, new_tf, new_tc


def bfs(source, adj_fn):
    d = {source: 0}
    q = deque([source])
    while q:
        u = q.popleft()
        for v, *_ in adj_fn(u):
            if v not in d:
                d[v] = d[u] + 1
                q.append(v)
    return d


def prune(labels):
    """labels: list of (wait, ly, names, tf, tc, path, lys).

    The future of a label only depends on the pending cooldown (which will be
    waited out), the current fatigue (next cooldown) and the fatigue left once
    the cooldown is waited out (next fatigue); everything downstream grows
    monotonically with these. A label is therefore dominated if another one is
    <= in (wait incl. pending cooldown, LY, name sequence, post-wait fatigue,
    fatigue)."""
    def key(l):
        wait, ly, names, tf, tc = l[0], l[1], l[2], l[3], l[4]
        return (round(wait + tc, 9), round(ly, 9), names,
                round(tf, 9), round(tf, 9))

    keyed = sorted(((key(l), l) for l in labels), key=lambda kl: kl[0])
    kept = []
    front = []
    for k, l in keyed:
        wait, ly, names, rest, ftf = k
        if any(fw <= wait and fly <= ly and fnames <= names and fr <= rest and ft <= ftf
               for fw, fly, fnames, fr, ft in front):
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
    end_hs = is_high_sec(systems[end_sys])
    if not end_hs and not is_valid_destination(systems[end_sys]):
        raise PlannerError(f"Invalid end station (pochven/zarzakh): {args.end}")
    if args.max_extra_gates < 0:
        raise PlannerError("--max-extra-gates must be a non-negative int")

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

    gates = load_gates(args.sde) if args.cloak else {}

    def adj(u):
        """Return list of (dest, distance, gate_origin_or_None)."""
        if u not in adj_cache:
            best = {}
            for v, d in grid.neighbors(u, rng):
                best[v] = (d, 0, "", None)
            for g in gates.get(u, ()):
                if g not in systems or not can_jump_from(systems[g]):
                    continue
                gname = systems[g]["name"]
                for v, d in grid.neighbors(g, rng, exclude=(u,)):
                    cand = (d, 1, gname, g)
                    if v not in best or cand[:3] < best[v][:3]:
                        best[v] = cand
            adj_cache[u] = [(v, c[0], c[3]) for v, c in best.items()]
        return adj_cache[u]

    factor = (100 - args.reduction) / 100.0

    if not end_hs:
        if start_sys == end_sys:
            return Plan(systems, sys_stations, [], factor, start_sys, args.end, None)
        hops = find_route(start_sys, end_sys, adj, systems, factor)
        if hops is None:
            raise PlannerError("No route found")
        return Plan(systems, sys_stations, hops[0], factor, start_sys, args.end, None)

    if start_sys == end_sys:
        return Plan(systems, sys_stations, [], factor, start_sys, args.end, None)

    # High-sec destination: jump to a low/null station next to a gate leading
    # into high sec, then take gates (high sec only) to the destination.
    all_gates = gates if gates else load_gates(args.sde)
    hs_dist = {end_sys: 0}
    hs_parent = {end_sys: None}
    q = deque([end_sys])
    while q:
        x = q.popleft()
        for y in sorted(all_gates.get(x, ()), key=lambda s: systems[s]["name"] if s in systems else ""):
            if y in systems and y not in hs_dist and is_high_sec(systems[y]):
                hs_dist[y] = hs_dist[x] + 1
                hs_parent[y] = x
                q.append(y)
    entries = []  # (entry_sys, hs_sys, gate_count)
    for h, dh in hs_dist.items():
        for n in all_gates.get(h, ()):
            if n in nodes:
                entries.append((n, h, dh + 1))
    if not entries:
        raise PlannerError("No route found")
    min_gates = min(e[2] for e in entries)
    entries = [e for e in entries if e[2] <= min_gates + args.max_extra_gates]

    station_pos = load_station_positions(args.sde, {e[0] for e in entries})
    gate_pos = load_stargate_positions(args.sde, {e[0] for e in entries}, systems)
    cands = []
    for n, h, g in entries:
        gp = gate_pos.get((n, systems[h]["name"]))
        if gp is None:
            continue
        best_st = None
        for name in sys_stations.get(n, ()):
            sp = station_pos.get(name)
            if sp is None:
                continue
            d = dist(sp, gp)
            if best_st is None or (d, name) < best_st:
                best_st = (d, name)
        if best_st is None:
            continue
        cands.append((best_st[0], g, n, h, best_st[1]))
    cands.sort(key=lambda c: (c[0], c[1]))

    def gate_path(n, h):
        path = [n, h]
        while hs_dist[path[-1]] > 0:
            cur = path[-1]
            path.append(min((y for y in all_gates.get(cur, ())
                             if hs_dist.get(y) == hs_dist[cur] - 1),
                            key=lambda s: systems[s]["name"]))
        return path

    best = None
    route_cache = {}
    idx = 0
    while idx < len(cands):
        # Group candidates sharing (distance to gate, gate count).
        grp_key = (round(cands[idx][0], 3), cands[idx][1])
        group = []
        while idx < len(cands) and (round(cands[idx][0], 3), cands[idx][1]) == grp_key:
            group.append(cands[idx])
            idx += 1
        for d, g, n, h, st in group:
            if n not in route_cache:
                route_cache[n] = ([], (0, 0.0, ())) if n == start_sys else \
                    find_route(start_sys, n, adj, systems, factor)
            r = route_cache[n]
            if r is None:
                continue
            hops, (wait, ly, names) = r
            gp = gate_path(n, h)
            gnames = tuple(systems[s]["name"] for s in gp)
            key = (len(hops), wait, round(ly, 9), names + gnames)
            if best is None or key < best[0]:
                best = (key, hops, st, gp)
        if best is not None:
            break
    if best is None:
        raise PlannerError("No route found")
    _, hops, st, gp = best
    return Plan(systems, sys_stations, hops, factor, start_sys, st, gp)


class Plan:
    def __init__(self, systems, sys_stations, hops, factor, start_sys, last_dock, gate_path):
        self.systems = systems
        self.sys_stations = sys_stations
        self.hops = hops
        self.factor = factor
        self.start_sys = start_sys
        self.last_dock = last_dock
        self.gate_path = gate_path


def find_route(start_sys, end_sys, adj, systems, factor):
    """Min-jumps, then min wait, then min LY, then lexicographic route.

    Returns (hops, (wait_minutes, ly, names)) or None."""
    if start_sys == end_sys:
        return [], (0, 0.0, ())
    ds = bfs(start_sys, adj)
    if end_sys not in ds:
        return None
    K = ds[end_sys]
    # Gate-assisted edges are not symmetric: compute hop distances to the end
    # on the reversed graph restricted to nodes that can lie on a shortest path.
    radj = {}
    for u, du in ds.items():
        if du >= K:
            continue
        for v, *_ in adj(u):
            if ds.get(v) == du + 1:
                radj.setdefault(v, []).append(u)
    de = {end_sys: 0}
    q = deque([end_sys])
    while q:
        x = q.popleft()
        for u in radj.get(x, ()):
            if u not in de:
                de[u] = de[x] + 1
                q.append(u)
    # Layered label search over the shortest-hop DAG.
    labels = {start_sys: [(0.0, 0.0, (), 0.0, 0.0, (start_sys,), ())]}
    for k in range(K):
        nxt = {}
        for u, lst in labels.items():
            for v, d, g in adj(u):
                if ds.get(v) != k + 1 or de.get(v) != K - k - 1:
                    continue
                eff = factor * d
                vname = systems[v]["name"]
                for wait, ly, names, tf, tc, path, lys in lst:
                    w, ntf, ntc = jump_state(tf, tc, eff)
                    nxt.setdefault(v, []).append(
                        (wait + w, ly + d, names + (vname,), ntf, ntc, path + (v,), lys + ((d, g),)))
        if k == K - 1:
            labels = nxt
            break
        labels = {v: prune(lst) for v, lst in nxt.items()}
    best = min(labels[end_sys], key=lambda l: (round(l[0], 9), round(l[1], 9), l[2]))
    return (list(zip(best[5][1:], best[6])),
            (round(best[0], 9), round(best[1], 9), best[2]))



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
    p.add_argument("--cloak", action="store_true")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates", type=int, default=0)
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "plan":
        argv = argv[1:]
    args = p.parse_args(argv)

    try:
        pl = plan(args)
    except PlannerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    systems, sys_stations, hops, factor, start_sys = (
        pl.systems, pl.sys_stations, pl.hops, pl.factor, pl.start_sys)

    def sysfmt(s):
        return f"{systems[s]['name']} ({fmt_sec(systems[s]['security'])})"

    out = [f"START: {args.start}"]
    tf = tc = 0.0
    waited = 0.0
    total_ly = 0.0
    total_iso = 0.0
    for i, (sid, (d, gate)) in enumerate(hops):
        w, tf, tc = jump_state(tf, tc, factor * d)
        waited += w
        iso = args.fuel * d
        total_iso += iso
        total_ly += d
        dock = pl.last_dock if i == len(hops) - 1 else sys_stations[sid][0]
        out.append("UNDOCK")
        if gate is not None:
            here = hops[i - 1][0] if i > 0 else start_sys
            out.append(f"GO: {sysfmt(here)} -> {sysfmt(gate)}")
        out.append(f"JUMP {d:.2f} LY: {systems[sid]['name']} ({ceil_eps(iso / 1000)}K isotopes)")
        out.append(f"DOCK: {dock}")
    if pl.gate_path:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(sysfmt(s) for s in pl.gate_path))
        out.append(f"DOCK: {args.end}")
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
