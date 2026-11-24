#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import defaultdict

LY_METERS = 9460730472580800.0
POCHVEN_REGION = "10000070"
ZARZAKH_SYSTEM_NAME = "Zarzakh"
EPS = 1e-9
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0


class PlanError(Exception):
    pass


def open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".csv.bz2")
    if not os.path.exists(path):
        plain = os.path.join(sde_dir, name + ".csv")
        if os.path.exists(plain):
            return open(plain, "rt", newline="", encoding="utf-8")
        raise PlanError(f"missing SDE file: {path}")
    return bz2.open(path, "rt", newline="", encoding="utf-8")


class Universe:
    def __init__(self, sde_dir, load_gates=False):
        self.systems = {}  # id -> dict(name, pos, sec, region)
        with open_csv(sde_dir, "mapSolarSystems") as fh:
            for row in csv.DictReader(fh):
                try:
                    pos = (float(row["x"]) / LY_METERS,
                           float(row["y"]) / LY_METERS,
                           float(row["z"]) / LY_METERS)
                    sec = float(row["security"])
                except (ValueError, KeyError):
                    continue
                self.systems[row["solarSystemID"]] = {
                    "name": row["solarSystemName"],
                    "pos": pos,
                    "sec": sec,
                    "region": row["regionID"],
                }
        self.stations = {}  # name -> (station id int, system id)
        self.station_pos = {}  # name -> (x, y, z) meters
        self.system_stations = defaultdict(list)
        with open_csv(sde_dir, "staStations") as fh:
            for row in csv.DictReader(fh):
                sid = row["solarSystemID"]
                if sid not in self.systems:
                    continue
                name = row["stationName"]
                try:
                    stid = int(row["stationID"])
                except ValueError:
                    continue
                self.stations[name] = (stid, sid)
                try:
                    self.station_pos[name] = (float(row["x"]), float(row["y"]),
                                              float(row["z"]))
                except (ValueError, KeyError):
                    pass
                self.system_stations[sid].append((stid, name))
        self.gates = defaultdict(set)
        if load_gates:
            with open_csv(sde_dir, "mapSolarSystemJumps") as fh:
                for row in csv.DictReader(fh):
                    a, b = row["fromSolarSystemID"], row["toSolarSystemID"]
                    if a in self.systems and b in self.systems:
                        self.gates[a].add(b)
                        self.gates[b].add(a)

    def load_stargates(self, sde_dir):
        """(system id, destination system id) -> gate position (meters)."""
        by_name = {v["name"]: k for k, v in self.systems.items()}
        self.stargates = {}
        with open_csv(sde_dir, "mapDenormalize") as fh:
            header = next(csv.reader([fh.readline()]))
            gi = header.index("groupID")
            si = header.index("solarSystemID")
            ni = header.index("itemName")
            xi, yi, zi = (header.index(k) for k in "xyz")
            for line in fh:
                if ",10," not in line:
                    continue
                row = next(csv.reader([line]))
                if len(row) <= max(gi, ni) or row[gi] != "10":
                    continue
                name = row[ni]
                if not (name.startswith("Stargate (") and name.endswith(")")):
                    continue
                dest = by_name.get(name[len("Stargate ("):-1])
                if dest is None:
                    continue
                try:
                    pos = (float(row[xi]), float(row[yi]), float(row[zi]))
                except ValueError:
                    continue
                self.stargates[(row[si], dest)] = pos

    def is_high_sec(self, sys_id):
        return math.floor(self.systems[sys_id]["sec"] * 10 + 0.5 + EPS) / 10 >= 0.5

    def is_forbidden_end(self, sys_id):
        s = self.systems[sys_id]
        return s["region"] == POCHVEN_REGION or s["name"] == ZARZAKH_SYSTEM_NAME

    def sec_text(self, sys_id):
        v = math.floor(self.systems[sys_id]["sec"] * 10 + 0.5 + EPS) / 10
        if v == 0 and self.systems[sys_id]["sec"] < 0:
            return "-0.0"
        return f"{v:.1f}"

    def is_jumpable_destination(self, sys_id):
        s = self.systems[sys_id]
        if s["region"] == POCHVEN_REGION:
            return False
        if s["name"] == ZARZAKH_SYSTEM_NAME:
            return False
        # Security rounded to one decimal (half up); >= 0.5 is high sec.
        if math.floor(s["sec"] * 10 + 0.5 + EPS) / 10 >= 0.5:
            return False
        return True

    def dock_station(self, sys_id):
        return min(name for _, name in self.system_stations[sys_id])

    def dist(self, a, b):
        return math.dist(self.systems[a]["pos"], self.systems[b]["pos"])


class Grid:
    def __init__(self, uni, nodes, cell):
        self.uni = uni
        self.cell = cell
        self.cells = defaultdict(list)
        for n in nodes:
            self.cells[self.key(uni.systems[n]["pos"])].append(n)

    def key(self, pos):
        return tuple(int(math.floor(c / self.cell)) for c in pos)

    def neighbors(self, node, rng):
        return self.near(self.uni.systems[node]["pos"], rng, exclude=node)

    def near(self, pos, rng, exclude=None):
        kx, ky, kz = self.key(pos)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for m in self.cells.get((kx + dx, ky + dy, kz + dz), ()):
                        if m == exclude:
                            continue
                        d = math.dist(pos, self.uni.systems[m]["pos"])
                        if d <= rng:
                            out.append((m, d))
        return out


def apply_jump(state, d, reduction):
    """state = (tf, tc) right after previous jump. Returns (wait, tf, tc)."""
    tf, tc = state
    wait = 0.0
    if tc > 0:
        wait = tc
        tf = max(0.0, tf - tc)
        tc = 0.0
    eff = d * (100 - reduction) / 100.0
    if tf <= 0 and tc <= 0:
        new_tf = 10.0 * (1 + eff)
        new_tc = 1 + eff
    else:
        new_tf = max(tf, 10.0) * (1 + eff)
        new_tc = tf / 10.0
    new_tf = min(max(new_tf, 0.0), MAX_FATIGUE)
    new_tc = min(max(new_tc, 0.0), MAX_COOLDOWN)
    return wait, new_tf, new_tc


def ceil_minutes(x):
    if x <= EPS:
        return 0
    return int(math.ceil(x - EPS))


class Route:
    __slots__ = ("path", "legs", "vias", "ly", "wait", "names")

    def __init__(self, path, legs, vias, ly, wait, names):
        self.path, self.legs, self.vias, self.ly = path, legs, vias, ly
        self.wait, self.names = wait, names


LY_TIE_EPS = 1e-9
MAX_TIED_ROUTES = 100000


def plan(uni, start_sys, end_sys, rng, reduction, cloak=False):
    """Ranking: min jumps > min total LY > min waiting > system names.

    With ``cloak`` every undock may first take one stargate out of the
    docked system and jump from the system on the other side.
    """
    nodes = [s for s in uni.system_stations if uni.is_jumpable_destination(s)]
    if start_sys == end_sys:
        raise PlanError("start and end are in the same system")
    grid = Grid(uni, nodes, float(rng))
    cache = {}

    def succ_map(u):
        """v -> (distance, via) with the best origin for each target."""
        res = cache.get(u)
        if res is not None:
            return res
        res = {}
        origins = [(u, None)]
        if cloak:
            origins += sorted(((g, g) for g in uni.gates.get(u, ())),
                              key=lambda o: uni.systems[o[0]]["name"])
        for o, via in origins:
            for v, d in grid.near(uni.systems[o]["pos"], rng):
                if v == u or v == o:
                    continue
                cur = res.get(v)
                if cur is None or d < cur[0] - EPS:
                    res[v] = (d, via)
        cache[u] = res
        return res

    # Forward BFS from start; collect reverse edges for the backward BFS.
    from_start = {start_sys: 0}
    rev = defaultdict(list)
    frontier = [start_sys]
    while frontier:
        nxt = []
        for u in frontier:
            for v in succ_map(u):
                rev[v].append(u)
                if v not in from_start:
                    from_start[v] = from_start[u] + 1
                    nxt.append(v)
        frontier = nxt
    if end_sys not in from_start:
        raise PlanError("no route found")
    n = from_start[end_sys]
    to_end = {end_sys: 0}
    frontier = [end_sys]
    while frontier:
        nxt = []
        for v in frontier:
            for u in rev.get(v, ()):
                if u not in to_end:
                    to_end[u] = to_end[v] + 1
                    nxt.append(u)
        frontier = nxt

    # Layered DAG of systems lying on some minimum-jump route.
    layers = [[] for _ in range(n + 1)]
    for v, k in from_start.items():
        if to_end.get(v) == n - k:
            layers[k].append(v)

    edges = {}
    rest = {end_sys: 0.0}  # minimal LY from node to end along the DAG
    for k in range(n - 1, -1, -1):
        for u in layers[k]:
            es = [(v, d, via) for v, (d, via) in succ_map(u).items()
                  if v in rest and from_start.get(v) == k + 1
                  and to_end.get(v) == n - k - 1]
            if not es:
                continue
            edges[u] = es
            rest[u] = min(d + rest[v] for v, d, _ in es)
    if start_sys not in rest:
        raise PlanError("no route found")
    best_ly = rest[start_sys]

    # Enumerate all LY-optimal routes (ties are rare) and rank them.
    routes = []
    stack = [(start_sys, 0.0, [start_sys], [], [])]
    while stack:
        u, ly, path, legs, vias = stack.pop()
        if u == end_sys:
            routes.append((path, legs, vias, ly))
            if len(routes) >= MAX_TIED_ROUTES:
                break
            continue
        for v, d, via in edges.get(u, ()):
            if ly + d + rest[v] <= best_ly + LY_TIE_EPS:
                stack.append((v, ly + d, path + [v], legs + [d],
                              vias + [via]))
    best = None
    for path, legs, vias, ly in routes:
        tf = tc = wait = 0.0
        for d in legs:
            w, tf, tc = apply_jump((tf, tc), d, reduction)
            wait += w
        r = Route(path, legs, vias, ly, wait,
                  tuple(uni.systems[s]["name"] for s in path))
        key = (ceil_minutes(r.wait), r.names)
        if best is None or key < best[0]:
            best = (key, r)
    return best[1]


def fmt_hhmm(minutes):
    m = ceil_minutes(minutes)
    return f"{m // 60:02d}:{m % 60:02d}"


def kilo_ceil(isotopes):
    return int(math.ceil(isotopes / 1000.0 - EPS)) if isotopes > EPS else 0


def bounded_int(lo, hi):
    def conv(text):
        try:
            v = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid int value: {text!r}")
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError(
                f"value must be in [{lo},{hi}], got {v}")
        return v
    return conv


def high_sec_entrances(uni, dest_sys):
    """Candidate (station->gate distance, hs gates, entrance, first HS, station).

    An entrance is a jumpable (non-HS) system with a station and a stargate
    into a high-sec system from which the destination is reachable through
    high sec only.
    """
    hs_dist = {dest_sys: 0}
    frontier = [dest_sys]
    while frontier:
        nxt = []
        for u in frontier:
            for v in uni.gates.get(u, ()):
                if v not in hs_dist and uni.is_high_sec(v):
                    hs_dist[v] = hs_dist[u] + 1
                    nxt.append(v)
        frontier = nxt
    cands = []
    for h, k in hs_dist.items():
        for e in uni.gates.get(h, ()):
            if (not uni.is_jumpable_destination(e)
                    or not uni.system_stations.get(e)):
                continue
            gpos = uni.stargates.get((e, h))
            best = None
            for _, name in uni.system_stations[e]:
                spos = uni.station_pos.get(name)
                d = math.dist(spos, gpos) if spos and gpos else math.inf
                if best is None or (d, name) < best:
                    best = (d, name)
            cands.append((best[0], k + 1, e, h, best[1]))
    return cands, hs_dist


def high_sec_path(uni, first, dest_sys, hs_dist):
    """Shortest HS gate path first->dest.  Among equally short paths the one
    whose alphabetically sorted list of system names is smallest wins."""
    memo = {}

    def best(u):
        # Returns (sorted names, path) of the best suffix starting at u.
        if u in memo:
            return memo[u]
        name = uni.systems[u]["name"]
        if u == dest_sys:
            res = ((name,), (u,))
        else:
            res = None
            for v in uni.gates.get(u, ()):
                if hs_dist.get(v) != hs_dist[u] - 1:
                    continue
                key, path = best(v)
                cand = (tuple(sorted(key + (name,))), (u,) + path)
                if res is None or cand < res:
                    res = cand
        memo[u] = res
        return res

    return list(best(first)[1])


def jump_counts(uni, start_sys, rng, cloak):
    """Minimum number of jumps from start to every reachable station system."""
    nodes = [s for s, st in uni.system_stations.items()
             if st and uni.is_jumpable_destination(s)]
    grid = Grid(uni, nodes, float(rng))
    seen = {start_sys: 0}
    frontier = [start_sys]
    while frontier:
        nxt = []
        for u in frontier:
            origins = [u]
            if cloak:
                origins += list(uni.gates.get(u, ()))
            for o in origins:
                for v, _ in grid.near(uni.systems[o]["pos"], rng):
                    if v not in seen and v != o:
                        seen[v] = seen[u] + 1
                        nxt.append(v)
        frontier = nxt
    return seen


def plan_high_sec(uni, start_sys, dest_sys, rng, reduction, cloak,
                  max_extra):
    """Returns (route or None, entrance, entrance station, gate path).

    Entrances needing at most min HS gates + max_extra gates are ranked by
    min jumps > min waiting > total LY > HS gates > system names.  The
    station->gate distance only picks the station inside the entrance.
    """
    cands, hs_dist = high_sec_entrances(uni, dest_sys)
    if not cands:
        raise PlanError("no low/null sec entrance into high sec found")
    min_gates = min(c[1] for c in cands)
    per_entrance = {}
    for c in sorted(c for c in cands if c[1] <= min_gates + max_extra):
        per_entrance.setdefault(c[2], c)
    counts = jump_counts(uni, start_sys, rng, cloak)
    reach = [c for e, c in per_entrance.items() if e in counts]
    if not reach:
        raise PlanError("no route found")
    min_jumps = min(counts[c[2]] for c in reach)
    best = None
    for dist, gates, e, h, station in reach:
        if counts[e] != min_jumps:
            continue
        gate_path = [e] + high_sec_path(uni, h, dest_sys, hs_dist)
        names = tuple(uni.systems[s]["name"] for s in gate_path)
        if e == start_sys:
            r = None
            key = (0, 0, 0.0, gates, names)
        else:
            try:
                r = plan(uni, start_sys, e, rng, reduction, cloak=cloak)
            except PlanError:
                continue
            key = (len(r.legs), ceil_minutes(r.wait), round(r.ly, 9), gates,
                   r.names + names)
        if best is None or key < best[0]:
            best = (key, (r, e, station, gate_path))
    if best is None:
        raise PlanError("no route found")
    return best[1]


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan Jump Freighter runs.")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=bounded_int(5, 10), default=10)
    p.add_argument("--fuel", type=bounded_int(1, 10000), default=10000)
    p.add_argument("--reduction", type=bounded_int(0, 100), default=90)
    p.add_argument("--cloak", action="store_true",
                   help="once per undock, take a gate then jump from cloak")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                   type=bounded_int(0, 10 ** 6), default=0,
                   help="extra high-sec gates accepted for a closer station")
    args = p.parse_args(argv)

    try:
        uni = Universe(args.sde, load_gates=True)
        if args.start not in uni.stations:
            raise PlanError(f"start is not a known station: {args.start}")
        if args.end not in uni.stations:
            raise PlanError(f"end is not a known station: {args.end}")
        start_sys = uni.stations[args.start][1]
        end_sys = uni.stations[args.end][1]
        if uni.is_forbidden_end(end_sys):
            raise PlanError("end station must not be in pochven or zarzakh")
        gate_path = None
        entry_station = args.end
        if uni.is_high_sec(end_sys):
            if start_sys == end_sys:
                raise PlanError("start and end are in the same system")
            uni.load_stargates(args.sde)
            best, _, entry_station, gate_path = plan_high_sec(
                uni, start_sys, end_sys, args.range, args.reduction,
                args.cloak, args.max_extra_gates)
        else:
            best = plan(uni, start_sys, end_sys, args.range, args.reduction,
                        cloak=args.cloak)
    except PlanError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    legs = best.legs if best is not None else []
    out = [f"START: {args.start}"]
    total_iso = 0.0
    tf = tc = 0.0
    total_wait = 0.0
    for i, d in enumerate(legs):
        sys_id = best.path[i + 1]
        iso = d * args.fuel
        total_iso += iso
        w, tf, tc = apply_jump((tf, tc), d, args.reduction)
        total_wait += w
        dock = (entry_station if i == len(legs) - 1
                else uni.dock_station(sys_id))
        out.append("UNDOCK")
        via = best.vias[i]
        if via is not None:
            src = best.path[i]
            out.append(f"GO: {uni.systems[src]['name']} "
                       f"({uni.sec_text(src)}) -> "
                       f"{uni.systems[via]['name']} ({uni.sec_text(via)})")
        out.append(f"JUMP {d:.2f} LY: {uni.systems[sys_id]['name']} "
                   f"({kilo_ceil(iso):,}K isotopes)")
        out.append(f"DOCK: {dock}")
    if gate_path is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{uni.systems[s]['name']} ({uni.sec_text(s)})"
            for s in gate_path))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_hhmm(tc)}")
    out.append(f"  End Fatigue: {fmt_hhmm(tf)}")
    out.append(f"  Isotopes Used: {kilo_ceil(total_iso):,}K")
    out.append(f"  Time Waiting: {fmt_hhmm(total_wait)}")
    out.append(f"  Total LY: {sum(legs):.2f}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
