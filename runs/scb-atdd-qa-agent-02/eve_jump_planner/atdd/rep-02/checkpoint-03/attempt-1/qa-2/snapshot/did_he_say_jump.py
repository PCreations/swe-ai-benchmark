#!/usr/bin/env python3
"""Jump Freighter logistics planner."""
import argparse
import bz2
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

LY_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
WORMHOLE_REGION_MIN = 11000000
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0
EPS = 1e-9
ROUTE_REDUCTION = 90


class PlanError(Exception):
    pass


def _open_csv(sde: Path, name: str):
    path = sde / f"{name}.csv.bz2"
    if not path.exists():
        plain = sde / f"{name}.csv"
        if plain.exists():
            return open(plain, "rt", newline="", encoding="utf-8")
        raise PlanError(f"missing SDE file: {path}")
    return bz2.open(path, "rt", newline="", encoding="utf-8")


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def load_sde(sde: Path):
    systems = {}
    with _open_csv(sde, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            sid = _int(row.get("solarSystemID"))
            if sid is None:
                continue
            systems[sid] = {
                "name": row["solarSystemName"],
                "region": _int(row.get("regionID")) or 0,
                "security": _float(row.get("security")),
                "pos": (
                    _float(row.get("x")) / LY_METERS,
                    _float(row.get("y")) / LY_METERS,
                    _float(row.get("z")) / LY_METERS,
                ),
            }
    stations = {}
    station_pos = {}
    by_system = defaultdict(list)
    with _open_csv(sde, "staStations") as fh:
        for row in csv.DictReader(fh):
            sid = _int(row.get("solarSystemID"))
            name = row.get("stationName")
            if sid is None or not name or sid not in systems:
                continue
            stations[name] = sid
            by_system[sid].append(name)
            station_pos[name] = (_float(row.get("x")), _float(row.get("y")), _float(row.get("z")))
    for lst in by_system.values():
        lst.sort()
    return systems, stations, by_system, station_pos


def load_gate_positions(sde: Path, systems):
    """In-system positions of stargates: {(from_sid, to_sid): (x, y, z)}."""
    by_name = {info["name"]: sid for sid, info in systems.items()}
    out = {}
    with _open_csv(sde, "mapDenormalize") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        idx = {k: i for i, k in enumerate(header)}
        gi, si, ni = idx["groupID"], idx["solarSystemID"], idx["itemName"]
        xi, yi, zi = idx["x"], idx["y"], idx["z"]
        for row in reader:
            if row[gi] != "10":
                continue
            sid = _int(row[si])
            name = row[ni]
            a, b = name.find("("), name.rfind(")")
            if sid is None or a < 0 or b < a:
                continue
            dest = by_name.get(name[a + 1:b])
            if dest is None:
                continue
            out[(sid, dest)] = (_float(row[xi]), _float(row[yi]), _float(row[zi]))
    return out


def load_gates(sde: Path, systems):
    gates = defaultdict(set)
    with _open_csv(sde, "mapSolarSystemJumps") as fh:
        for row in csv.DictReader(fh):
            a = _int(row.get("fromSolarSystemID"))
            b = _int(row.get("toSolarSystemID"))
            if a in systems and b in systems and a != b:
                gates[a].add(b)
                gates[b].add(a)
    return gates


def rounded_security(sec: float) -> float:
    return math.floor(sec * 10 + 0.5) / 10


def display_security(sec: float) -> str:
    r = rounded_security(sec)
    if r == 0 and sec < 0:
        r = -0.0
    return f"{r:.1f}"


def is_jumpable(sysinfo, sid) -> bool:
    if sid == ZARZAKH_SYSTEM:
        return False
    if sysinfo["region"] == POCHVEN_REGION or sysinfo["region"] >= WORMHOLE_REGION_MIN:
        return False
    if rounded_security(sysinfo["security"]) >= 0.5:
        return False
    return True


def distance(a, b) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


class Grid:
    def __init__(self, positions, cell):
        self.cell = cell
        self.buckets = defaultdict(list)
        self.positions = positions
        for sid, p in positions.items():
            self.buckets[self._key(p)].append(sid)

    def _key(self, p):
        c = self.cell
        return (math.floor(p[0] / c), math.floor(p[1] / c), math.floor(p[2] / c))

    def neighbors(self, p, rng):
        kx, ky, kz = self._key(p)
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for sid in self.buckets.get((kx + dx, ky + dy, kz + dz), ()):
                        d = distance(p, self.positions[sid])
                        if d <= rng:
                            out.append((sid, d))
        return out


def jump_step(tf, tc, d, reduction):
    """Apply one jump: returns (wait, tf, tc) given state before waiting."""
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
    new_tf = max(0.0, min(new_tf, MAX_FATIGUE))
    new_tc = max(0.0, min(new_tc, MAX_COOLDOWN))
    return wait, new_tf, new_tc


def ceil_minutes(m: float) -> int:
    return max(0, math.ceil(m - EPS))


def make_edges(systems, by_system, rng, gates=None):
    nodes = {sid for sid in by_system if is_jumpable(systems[sid], sid)}
    positions = {sid: systems[sid]["pos"] for sid in nodes}
    grid = Grid(positions, float(rng))

    edge_cache = {}

    def edges(u):
        """Jump options from docked system u: {v: (distance, gate or None)}.

        With gates enabled, the pilot may take one stargate after undocking
        and jump from the neighbouring system instead; the shortest launch
        point is kept per destination (direct jump preferred on ties).
        """
        if u in edge_cache:
            return edge_cache[u]
        out = {}
        for v, d in grid.neighbors(systems[u]["pos"], rng):
            if v != u:
                out[v] = (d, None)
        if gates:
            for g in sorted(gates.get(u, ()), key=lambda g: systems[g]["name"]):
                if g == ZARZAKH_SYSTEM:
                    continue
                for v, d in grid.neighbors(systems[g]["pos"], rng):
                    if v == u or v == g:
                        continue
                    cur = out.get(v)
                    if cur is None or d < cur[0] - EPS:
                        out[v] = (d, g)
        edge_cache[u] = out
        return out

    return edges


def bfs_jumps(edges, src):
    """Minimum jump counts from src to every reachable system."""
    dist = {src: 0}
    frontier = [src]
    while frontier:
        nxt = []
        for u in frontier:
            for v in edges(u):
                if v not in dist:
                    dist[v] = dist[u] + 1
                    nxt.append(v)
        frontier = nxt
    return dist


def plan(systems, by_system, start_sid, end_sid, rng, gates=None, edges=None, ds=None):
    if start_sid == end_sid:
        raise PlanError("start and end are in the same system")
    if edges is None:
        edges = make_edges(systems, by_system, rng, gates)

    def bfs_fwd(src):
        dist = {src: 0}
        frontier = [src]
        while frontier:
            nxt = []
            for u in frontier:
                for v in edges(u):
                    if v not in dist:
                        dist[v] = dist[u] + 1
                        nxt.append(v)
            frontier = nxt
        return dist

    if ds is None:
        ds = bfs_fwd(start_sid)
    if end_sid not in ds:
        raise PlanError("no route found within jump range")
    # Backward distances restricted to systems reachable from the start.
    rev = defaultdict(list)
    for u in ds:
        for v in edges(u):
            rev[v].append(u)
    de = {end_sid: 0}
    frontier = [end_sid]
    while frontier:
        nxt = []
        for v in frontier:
            for u in rev[v]:
                if u not in de:
                    de[u] = de[v] + 1
                    nxt.append(u)
        frontier = nxt
    total = ds[end_sid]

    # Layered DAG of all minimum-jump routes.
    layers = defaultdict(list)
    layers[0].append(start_sid)
    for sid, k in ds.items():
        if k > 0 and de.get(sid) == total - k:
            layers[k].append(sid)
    succ = {}
    for k in range(total):
        for u in layers[k]:
            succ[u] = [(v, d, g) for v, (d, g) in edges(u).items()
                       if ds.get(v) == k + 1 and de.get(v) == total - k - 1]

    # best[v] = (min LY to end, system names of that completion) in min jumps.
    best = {end_sid: (0.0, ())}
    for k in range(total - 1, -1, -1):
        for u in layers[k]:
            opts = [(best[v][0] + d, (systems[v]["name"],) + best[v][1])
                    for v, d, _g in succ[u] if v in best]
            if opts:
                best[u] = min(opts)

    # Choose midpoints one at a time: Min Jumps (layered DAG) > Min Time
    # Waiting > Total Trip LY > lexicographic system names.  Route choice
    # always uses the default 90% reduction.
    u = start_sid
    tf = tc = 0.0
    ly = 0.0
    path = [start_sid]
    dists = []
    via = []
    for _ in range(total):
        cands = []
        for v, d, g in succ[u]:
            if v not in best:
                continue
            _w, ntf, ntc = jump_step(tf, tc, d, ROUTE_REDUCTION)
            cands.append((ceil_minutes(ntc), ly + d + best[v][0],
                          (systems[v]["name"],) + best[v][1], v, d, g))
        if not cands:
            raise PlanError("no route found")
        c = min(cands, key=lambda c: c[:3])
        _w, tf, tc = jump_step(tf, tc, c[4], ROUTE_REDUCTION)
        u = c[3]
        ly += c[4]
        path.append(u)
        dists.append(c[4])
        via.append(c[5])
    return path, dists, via


def simulate(dists, reduction):
    wait = tf = tc = 0.0
    for d in dists:
        w, tf, tc = jump_step(tf, tc, d, reduction)
        wait += w
    return wait, tf, tc


def is_high_sec(sysinfo) -> bool:
    return rounded_security(sysinfo["security"]) >= 0.5


def is_special(sysinfo, sid) -> bool:
    """Pochven, Zarzakh and wormhole space: never valid destinations."""
    return (sid == ZARZAKH_SYSTEM or sysinfo["region"] == POCHVEN_REGION
            or sysinfo["region"] >= WORMHOLE_REGION_MIN)


def hs_gate_distances(systems, gates, dest_sid):
    """BFS over high-sec systems only: {hs_sid: gates to reach dest_sid}."""
    dist = {dest_sid: 0}
    frontier = [dest_sid]
    while frontier:
        nxt = []
        for u in frontier:
            for v in gates.get(u, ()):
                if v not in dist and is_high_sec(systems[v]) and not is_special(systems[v], v):
                    dist[v] = dist[u] + 1
                    nxt.append(v)
        frontier = nxt
    return dist


def hs_entry_candidates(systems, by_system, station_pos, gates, gate_pos, dest_sid):
    """Entry options: (warp distance m, HS gates, entry sid, hs sid, station)."""
    hs_dist = hs_gate_distances(systems, gates, dest_sid)
    out = []
    for h, k in hs_dist.items():
        for e in gates.get(h, ()):
            if not is_jumpable(systems[e], e) or not by_system.get(e):
                continue
            gp = gate_pos.get((e, h))
            if gp is None:
                continue
            best = min((distance(gp, station_pos[st]), st) for st in by_system[e])
            out.append((best[0], k + 1, e, h, best[1]))
    return out, hs_dist


def hs_path(systems, gates, hs_dist, entry_sid, first_hs):
    """Gate path entry -> first_hs -> ... -> destination.

    Min gates first. Team decision (QA round 2): among equal-gate paths the
    one through higher-security systems wins (max sum of rounded security),
    then lexicographic system names.
    """
    memo = {}

    def best(u):
        # (negated security sum in tenths, names) of the best path u -> dest
        if u in memo:
            return memo[u]
        sec = round(rounded_security(systems[u]["security"]) * 10)
        if hs_dist[u] == 0:
            res = ((-sec, (systems[u]["name"],)), [u])
        else:
            opts = []
            for v in gates[u]:
                if hs_dist.get(v) == hs_dist[u] - 1:
                    (s, names), p = best(v)
                    opts.append(((s - sec, (systems[u]["name"],) + names), [u] + p))
            res = min(opts, key=lambda o: o[0])
        memo[u] = res
        return res

    return [entry_sid] + best(first_hs)[1]


def plan_high_sec(systems, by_system, station_pos, gates, gate_pos,
                  start_sid, dest_sid, rng, cloak_gates, max_extra):
    """Pick the entry station/gate and jump route for a high-sec destination.

    Candidates: entries needing at most min HS gates + max_extra gates.
    Preference among them: Min jumps > Min time waiting > Total LY >
    Distance to entrance gate > Min HS gates > lexicographic system names.
    Returns (path, dists, via, entry_station, gate_path).
    """
    cands, hs_dist = hs_entry_candidates(systems, by_system, station_pos,
                                         gates, gate_pos, dest_sid)
    if not cands:
        raise PlanError("no low-sec entry system connects to the destination")
    # Team decision (QA round 1): among entries within the gate budget the
    # jump route decides first (Min jumps > Min wait > Total LY, as for any
    # plan); warp distance to the entrance gate only breaks remaining ties,
    # followed by Min HS gates > lexicographic system names.
    min_gates = min(c[1] for c in cands)
    cands = [c for c in cands if c[1] <= min_gates + max_extra]
    edges = make_edges(systems, by_system, rng, cloak_gates)
    ds = bfs_jumps(edges, start_sid)
    cands = [c for c in cands if c[2] in ds]
    if not cands:
        raise PlanError("no route found within jump range")
    min_jumps = min(ds[c[2]] for c in cands)
    cands = sorted(c for c in cands if ds[c[2]] == min_jumps)
    options = []
    for d, ng, e, h, st in cands:
        if e == start_sid:
            path, dists, via = [start_sid], [], []
        else:
            try:
                path, dists, via = plan(systems, by_system, start_sid, e, rng,
                                        cloak_gates, edges=edges, ds=ds)
            except PlanError:
                continue
        gpath = hs_path(systems, gates, hs_dist, e, h)
        wait, _tf, _tc = simulate(dists, ROUTE_REDUCTION)
        names = tuple(systems[x]["name"] for x in path[1:] + gpath)
        options.append(((len(dists), ceil_minutes(wait), round(sum(dists), 9), d, ng, names),
                        (path, dists, via, st, gpath)))
    if options:
        return min(options, key=lambda o: o[0])[1]
    raise PlanError("no route found within jump range")


def fmt_time(m: float) -> str:
    mins = ceil_minutes(m)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def bounded_int(lo, hi):
    def parse(s):
        try:
            v = int(s.replace(",", ""))
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid integer: {s!r}")
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError(f"must be in [{lo},{hi}]")
        return v
    return parse


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan Jump Freighter runs.")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--sde", required=True)
    ap.add_argument("--range", type=bounded_int(5, 10), default=10)
    ap.add_argument("--fuel", type=bounded_int(1, 10000), default=10000)
    ap.add_argument("--reduction", type=bounded_int(0, 100), default=90)
    ap.add_argument("--cloak", action="store_true",
                    help="allow taking one stargate after each undock and jumping from cloak")
    ap.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                    type=bounded_int(0, 1000), default=0,
                    help="extra high-sec gates allowed for a closer entry station")
    args = ap.parse_args(argv)

    try:
        systems, stations, by_system, station_pos = load_sde(Path(args.sde))
        if args.start not in stations:
            raise PlanError(f"start is not a known station: {args.start}")
        if args.end not in stations:
            raise PlanError(f"end is not a known station: {args.end}")
        start_sid = stations[args.start]
        end_sid = stations[args.end]
        if is_special(systems[end_sid], end_sid):
            raise PlanError("end station must not be in pochven, zarzakh, or wormhole space")
        high_sec = is_high_sec(systems[end_sid])
        all_gates = load_gates(Path(args.sde), systems) if (args.cloak or high_sec) else None
        gates = all_gates if args.cloak else None
        gate_path = None
        last_dock = args.end
        if high_sec:
            gate_pos = load_gate_positions(Path(args.sde), systems)
            path, dists, via, last_dock, gate_path = plan_high_sec(
                systems, by_system, station_pos, all_gates, gate_pos,
                start_sid, end_sid, args.range, gates, args.max_extra_gates)
        else:
            path, dists, via = plan(systems, by_system, start_sid, end_sid, args.range, gates)
        wait, tf, tc = simulate(dists, args.reduction)
        ly = sum(dists)
    except PlanError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    out = [f"START: {args.start}"]
    total_iso = max(0, math.ceil(sum(dists) * args.fuel / 1000.0 - EPS))
    for i, (sid, d) in enumerate(zip(path[1:], dists)):
        iso_k = max(0, math.ceil(d * args.fuel / 1000.0 - EPS))
        out.append("UNDOCK")
        g = via[i]
        if g is not None:
            a = systems[path[i]]
            b = systems[g]
            out.append(f"GO: {a['name']} ({display_security(a['security'])}) -> "
                       f"{b['name']} ({display_security(b['security'])})")
        out.append(f"JUMP {d:.2f} LY: {systems[sid]['name']} ({iso_k:,}K isotopes)")
        dock = last_dock if i == len(dists) - 1 else by_system[sid][0]
        out.append(f"DOCK: {dock}")
    if gate_path is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{systems[x]['name']} ({display_security(systems[x]['security'])})"
            for x in gate_path))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(tc)}")
    out.append(f"  End Fatigue: {fmt_time(tf)}")
    out.append(f"  Isotopes Used: {total_iso:,}K")
    out.append(f"  Time Waiting: {fmt_time(wait)}")
    out.append(f"  Total LY: {ly:.2f}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
