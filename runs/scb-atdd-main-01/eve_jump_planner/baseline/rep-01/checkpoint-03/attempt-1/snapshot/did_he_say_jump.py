#!/usr/bin/env python3
"""Jump Freighter route planner."""
import argparse
import bz2
import csv
import heapq
import io
import math
import os
import sys
from collections import deque

LY_M = 9460730472580800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
EPS = 1e-9
FATIGUE_CAP = 300.0
COOLDOWN_CAP = 30.0


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde, name):
    path = os.path.join(sde, name + ".csv.bz2")
    if os.path.exists(path):
        return io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
    path = os.path.join(sde, name + ".csv")
    if os.path.exists(path):
        return open(path, encoding="utf-8", newline="")
    fail(f"Missing SDE file {name}.csv.bz2 in {sde}")


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class System:
    __slots__ = ("id", "name", "region", "x", "y", "z", "sec", "stations",
                 "station_pos")

    def __init__(self, sid, name, region, x, y, z, sec):
        self.id = sid
        self.name = name
        self.region = region
        self.x, self.y, self.z = x, y, z
        self.sec = sec
        self.stations = []
        self.station_pos = {}


def load(sde):
    systems = {}
    with open_csv(sde, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
                region = int(row["regionID"])
            except (TypeError, ValueError):
                continue
            x, y, z = fnum(row["x"]), fnum(row["y"]), fnum(row["z"])
            if x is None or y is None or z is None:
                continue
            sec = fnum(row.get("security"))
            systems[sid] = System(sid, row["solarSystemName"], region,
                                  x / LY_M, y / LY_M, z / LY_M,
                                  sec if sec is not None else -1.0)
    stations = {}
    with open_csv(sde, "staStations") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
            except (TypeError, ValueError):
                continue
            name = row["stationName"]
            if sid in systems:
                systems[sid].stations.append(name)
                stations[name] = sid
                pos = (fnum(row.get("x")), fnum(row.get("y")), fnum(row.get("z")))
                if None not in pos:
                    systems[sid].station_pos[name] = pos
    for s in systems.values():
        s.stations.sort()
    return systems, stations


def load_gates(sde, systems):
    gates = {}
    with open_csv(sde, "mapSolarSystemJumps") as fh:
        for row in csv.DictReader(fh):
            try:
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
            except (TypeError, ValueError):
                continue
            if a in systems and b in systems and a != b:
                gates.setdefault(a, set()).add(b)
                gates.setdefault(b, set()).add(a)
    return {k: sorted((systems[v] for v in vs), key=lambda x: x.name)
            for k, vs in gates.items()}


def load_stargates(sde, wanted):
    """Return {(system_id, destination_name): (x, y, z)} for systems in wanted."""
    res = {}
    with open_csv(sde, "mapDenormalize") as fh:
        header = next(csv.reader([fh.readline()]))
        idx = {h: i for i, h in enumerate(header)}
        gi, si = idx["groupID"], idx["solarSystemID"]
        for line in fh:
            parts = line.split(",", si + 1)
            if len(parts) <= si or parts[gi] != "10":
                continue
            try:
                sid = int(parts[si])
            except ValueError:
                continue
            if sid not in wanted:
                continue
            row = next(csv.reader([line]))
            name = row[idx["itemName"]]
            if name.startswith("Stargate (") and name.endswith(")"):
                dest = name[len("Stargate ("):-1]
            else:
                continue
            pos = (fnum(row[idx["x"]]), fnum(row[idx["y"]]), fnum(row[idx["z"]]))
            if None not in pos:
                res[(sid, dest)] = pos
    return res


def sec_str(sec):
    v = math.floor(sec * 10 + 0.5) / 10.0
    if v == 0:
        v = 0.0
    return f"{v:.1f}"


def is_highsec(sec):
    # Rounded to one decimal place (half up): >= 0.5 is high sec.
    return math.floor(sec * 10 + 0.5) >= 5


def is_valid_space(s):
    if s.id == ZARZAKH_SYSTEM or s.region == POCHVEN_REGION:
        return False
    return s.region < 11000000  # not wormhole / abyssal / void space


def is_valid_destination(s):
    return is_valid_space(s) and not is_highsec(s.sec)


def dist(a, b):
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def cell(s, rng):
    return (math.floor(s.x / rng), math.floor(s.y / rng), math.floor(s.z / rng))


def build_neighbors(nodes, rng):
    grid = {}
    for s in nodes:
        grid.setdefault(cell(s, rng), []).append(s)
    nbrs = {s.id: [] for s in nodes}
    for s in nodes:
        cx, cy, cz = cell(s, rng)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for t in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        if t.id == s.id:
                            continue
                        d = dist(s, t)
                        if d <= rng:
                            nbrs[s.id].append((t, d, None))
    return nbrs


def build_cloak_neighbors(nodes, rng, gates):
    """Edges reachable by optionally taking one gate then jumping."""
    grid = {}
    for s in nodes:
        grid.setdefault(cell(s, rng), []).append(s)

    def within(src):
        cx, cy, cz = cell(src, rng)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for t in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        if t.id == src.id:
                            continue
                        d = dist(src, t)
                        if d <= rng:
                            yield t, d

    nbrs = {}
    for s in nodes:
        best = {}
        for t, d in within(s):
            best[t.id] = (t, d, None)
        for g in gates.get(s.id, ()):
            for t, d in within(g):
                if t.id == s.id:
                    continue
                cur = best.get(t.id)
                if cur is None or d < cur[1] - EPS:
                    best[t.id] = (t, d, g)
        nbrs[s.id] = list(best.values())
    return nbrs


def bfs(src, nbrs):
    depth = {src: 0}
    q = deque([src])
    while q:
        u = q.popleft()
        for t, _, _ in nbrs[u]:
            if t.id not in depth:
                depth[t.id] = depth[u] + 1
                q.append(t.id)
    return depth


def jump(fatigue, cooldown, d, reduction):
    """Apply a jump of d LY to a (fatigue, cooldown) state."""
    eff = d * (100 - reduction) / 100.0
    if fatigue <= 0 and cooldown <= 0:
        new_f = 10.0 * (1 + eff)
        new_c = 1 + eff
    else:
        new_f = max(fatigue, 10.0) * (1 + eff)
        new_c = fatigue / 10.0
    new_f = max(0.0, min(new_f, FATIGUE_CAP))
    new_c = max(0.0, min(new_c, COOLDOWN_CAP))
    return new_f, new_c


def wait_out(fat, cd):
    """Wait for the cooldown to expire; returns (waited, fatigue, cooldown)."""
    if cd > 0:
        return cd, max(0.0, fat - cd), 0.0
    return 0.0, fat, cd


class Planner:
    def __init__(self, systems, start_sys, rng, reduction, gates=None):
        nodes = [s for s in systems.values()
                 if s.stations and is_valid_destination(s)]
        if start_sys not in nodes:
            nodes.append(start_sys)
        if gates is not None:
            nbrs = build_cloak_neighbors(nodes, rng, gates)
        else:
            nbrs = build_neighbors(nodes, rng)
        self.start = start_sys
        self.nbrs = nbrs
        self.reduction = reduction
        self.ds = bfs(start_sys.id, nbrs)
        self._rev = None
        self.by_id = {n.id: n for n in nodes}

    def rev(self):
        # Cloak edges are directional, so search backwards on reversed edges.
        if self._rev is None:
            rev = {sid: [] for sid in self.nbrs}
            for sid, lst in self.nbrs.items():
                for t, d, g in lst:
                    rev[t.id].append((self.by_id[sid], d, g))
            self._rev = rev
        return self._rev

    def plan(self, end_sys):
        start_sys, nbrs, ds = self.start, self.nbrs, self.ds
        reduction = self.reduction
        if start_sys.id == end_sys.id:
            return []
        if end_sys.id not in ds:
            return None
        de = bfs(end_sys.id, self.rev())
        k = ds[end_sys.id]
        # Restrict to the DAG of minimum-jump paths.
        dag = {}
        for sid, d0 in ds.items():
            if sid in de and d0 + de[sid] == k:
                dag[sid] = [(t, d, g) for t, d, g in nbrs[sid]
                            if ds.get(t.id) == d0 + 1
                            and de.get(t.id) == k - d0 - 1]

        # Best-first search over paths keyed by (wait in ceiled minutes,
        # total ly, system names).  Every component is non-decreasing as a
        # path is extended, so the first complete path popped is optimal.
        # Pruning: before the next jump a pilot always waits out the pending
        # cooldown, so the relevant state at a node is (wait including the
        # pending cooldown, fatigue left after that wait, ly).  A label that
        # is no better than an already-expanded label at the same node in all
        # three is dropped (Pareto dominance).
        heap = [(0, 0.0, (), start_sys.id, 0.0, 0.0, (), 0.0)]
        expanded = {}
        while heap:
            _, ly, names, sid, fat, cd, path, wait = heapq.heappop(heap)
            if sid == end_sys.id:
                return list(path)
            waited, f, c = wait_out(fat, cd)
            w_all = wait + waited
            fresh = (fat <= 0 and cd <= 0)
            seen = expanded.setdefault(sid, [])
            if any(w2 <= w_all + EPS and f2 <= f + EPS and l2 <= ly + EPS
                   and fr2 == fresh for (w2, f2, l2, fr2) in seen):
                continue
            seen.append((w_all, f, ly, fresh))
            for t, d, g in dag.get(sid, ()):
                nf, nc = jump(f, c, d, reduction)
                heapq.heappush(heap, (ceil_min(w_all), ly + d,
                                      names + (t.name,), t.id, nf, nc,
                                      path + ((t, d, g),), w_all))
        return None


def plan(systems, start_sys, end_sys, rng, reduction, gates=None):
    return Planner(systems, start_sys, rng, reduction, gates).plan(end_sys)


def path_stats(path, reduction):
    fat = cd = wait = ly = 0.0
    for t, d, g in path:
        waited, fat, cd = wait_out(fat, cd)
        wait += waited
        fat, cd = jump(fat, cd, d, reduction)
        ly += d
    return wait, ly


def hs_distances(systems, end_sys, gates):
    """Gate distance to end_sys travelling only through high sec systems."""
    dist_hs = {end_sys.id: 0}
    q = deque([end_sys.id])
    while q:
        u = q.popleft()
        for v in gates.get(u, ()):
            if v.id not in dist_hs and is_highsec(v.sec) and is_valid_space(v):
                dist_hs[v.id] = dist_hs[u] + 1
                q.append(v.id)
    return dist_hs


def hs_gate_path(entry, hs, dist_hs, gates):
    """Lexicographically smallest shortest high sec gate path entry->end."""
    route = [entry, hs]
    cur = hs
    while dist_hs[cur.id] > 0:
        cur = min((v for v in gates.get(cur.id, ())
                   if dist_hs.get(v.id) == dist_hs[cur.id] - 1),
                  key=lambda v: v.name)
        route.append(cur)
    return route


def plan_highsec(sde, systems, start_sys, start_station, end_sys, rng,
                 reduction, max_extra, cloak):
    """Plan a route to a high sec destination.

    Returns (path, entry_station, gate_route) or None."""
    all_gates = load_gates(sde, systems)
    if start_sys.id == end_sys.id:
        return [], None, None
    dist_hs = hs_distances(systems, end_sys, all_gates)
    planner = Planner(systems, start_sys, rng, reduction,
                      all_gates if cloak else None)
    # Candidate entry points: (entry system, high sec neighbour).
    cands = []
    for sid in dist_hs:
        for e in all_gates.get(sid, ()):
            if is_highsec(e.sec) or not is_valid_destination(e):
                continue
            if e.id != start_sys.id and (not e.stations or e.id not in planner.ds):
                continue
            cands.append((e, systems[sid], 1 + dist_hs[sid]))
    if not cands:
        return None
    min_gates = min(c[2] for c in cands)
    cands = [c for c in cands if c[2] <= min_gates + max_extra]
    gate_pos = load_stargates(sde, {c[0].id for c in cands})

    scored = []
    for e, h, ng in cands:
        gp = gate_pos.get((e.id, h.name))
        if e.id == start_sys.id:
            options = [start_station]
        else:
            options = e.stations
        best = None
        for st in options:
            sp = e.station_pos.get(st)
            if gp is None or sp is None:
                dd = float("inf")
            else:
                dd = math.dist(gp, sp)
            if best is None or (dd, st) < best:
                best = (dd, st)
        scored.append((best[0], ng, e, h, best[1]))
    top = min((s[0], s[1]) for s in scored)
    best = None
    for dd, ng, e, h, st in scored:
        if (dd, ng) != top:
            continue
        path = planner.plan(e)
        if path is None:
            continue
        route = hs_gate_path(e, h, dist_hs, all_gates)
        wait, ly = path_stats(path, reduction)
        key = (len(path), ceil_min(wait), ly,
               tuple(t.name for t, _, _ in path) + tuple(r.name for r in route),
               st)
        if best is None or key < best[0]:
            best = (key, path, st, route)
    if best is None:
        return None
    return best[1], best[2], best[3]


def ceil_min(x):
    return int(math.ceil(x - EPS)) if x > EPS else 0


def hhmm(minutes):
    m = ceil_min(minutes)
    return f"{m // 60:02d}:{m % 60:02d}"


def isotopes_k(d, fuel):
    v = d * fuel / 1000.0
    return int(math.ceil(v - EPS)) if v > EPS else 0


def main():
    p = argparse.ArgumentParser(description="Jump Freighter route planner")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10, dest="rng")
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true")
    p.add_argument("--max-extra-gates", "-gates", type=int, default=0,
                   dest="max_extra_gates")
    a = p.parse_args()

    if not 5 <= a.rng <= 10:
        fail("--range must be an integer in [5,10]")
    if not 1 <= a.fuel <= 10000:
        fail("--fuel must be an integer in [1,10000]")
    if not 0 <= a.reduction <= 100:
        fail("--reduction must be an integer in [0,100]")
    if a.max_extra_gates < 0:
        fail("--max-extra-gates must be a non-negative integer")
    if not os.path.isdir(a.sde):
        fail(f"SDE directory not found: {a.sde}")

    systems, stations = load(a.sde)
    if a.start not in stations:
        fail(f"Unknown start station: {a.start}")
    if a.end not in stations:
        fail(f"Unknown end station: {a.end}")
    start_sys = systems[stations[a.start]]
    end_sys = systems[stations[a.end]]
    if not is_valid_space(end_sys):
        fail(f"End station is not in a valid jump destination: {a.end}")

    entry_station = gate_route = None
    if is_highsec(end_sys.sec):
        res = plan_highsec(a.sde, systems, start_sys, a.start, end_sys,
                           a.rng, a.reduction, a.max_extra_gates, a.cloak)
        if res is None:
            fail("No route found")
        path, entry_station, gate_route = res
    else:
        gates = load_gates(a.sde, systems) if a.cloak else None
        path = plan(systems, start_sys, end_sys, a.rng, a.reduction, gates)
        if path is None:
            fail("No route found")

    out = [f"START: {a.start}"]
    fat = cd = wait = total_ly = 0.0
    total_iso = 0
    cur = start_sys
    for i, (t, d, g) in enumerate(path):
        waited, fat, cd = wait_out(fat, cd)
        wait += waited
        fat, cd = jump(fat, cd, d, a.reduction)
        iso = isotopes_k(d, a.fuel)
        total_iso += iso
        total_ly += d
        if i == len(path) - 1:
            dock = entry_station if gate_route is not None else a.end
        else:
            dock = t.stations[0]
        out.append("UNDOCK")
        if g is not None:
            out.append(f"GO: {cur.name} ({sec_str(cur.sec)}) -> "
                       f"{g.name} ({sec_str(g.sec)})")
        out.append(f"JUMP {d:.2f} LY: {t.name} ({iso:,}K isotopes)")
        out.append(f"DOCK: {dock}")
        cur = t
    if gate_route is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(f"{r.name} ({sec_str(r.sec)})"
                                        for r in gate_route))
        out.append(f"DOCK: {a.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {hhmm(cd)}")
    out.append(f"  End Fatigue: {hhmm(fat)}")
    out.append(f"  Isotopes Used: {total_iso:,}K")
    out.append(f"  Time Waiting: {hhmm(wait)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
