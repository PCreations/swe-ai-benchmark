#!/usr/bin/env python3
"""Jump Freighter logistics run planner."""
import argparse
import bz2
import csv
import io
import math
import os
import sys

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

LY_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
MAX_FATIGUE = 300.0
MAX_COOLDOWN = 30.0
EPS = 1e-9


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde, name):
    for fname in (name + ".bz2", name):
        path = os.path.join(sde, fname)
        if os.path.exists(path):
            if fname.endswith(".bz2"):
                fh = io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
            else:
                fh = open(path, encoding="utf-8", newline="")
            return csv.DictReader(fh)
    fail(f"Missing SDE file {name} in {sde}")


def to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def to_int(v, default=None):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def round_security(sec):
    return math.floor(sec * 10 + 0.5) / 10


def format_security(sec):
    """Security rounded to 1 decimal, keeping the sign (e.g. -0.0)."""
    r = round_security(sec)
    if r == 0 and sec < 0:
        r = -0.0
    return f"{r:.1f}"


class System:
    __slots__ = ("id", "name", "region", "x", "y", "z", "security", "stations")

    def __init__(self, sid, name, region, x, y, z, security):
        self.id = sid
        self.name = name
        self.region = region
        self.x = x / LY_METERS
        self.y = y / LY_METERS
        self.z = z / LY_METERS
        self.security = security
        self.stations = []


STATION_POS = {}


def load(sde):
    systems = {}
    for row in open_csv(sde, "mapSolarSystems.csv"):
        sid = to_int(row.get("solarSystemID"))
        if sid is None:
            continue
        systems[sid] = System(
            sid,
            row.get("solarSystemName", ""),
            to_int(row.get("regionID")),
            to_float(row.get("x")),
            to_float(row.get("y")),
            to_float(row.get("z")),
            to_float(row.get("security")),
        )
    stations = {}
    for row in open_csv(sde, "staStations.csv"):
        name = row.get("stationName")
        sid = to_int(row.get("solarSystemID"))
        if not name or sid not in systems:
            continue
        stations[name] = sid
        STATION_POS[name] = (to_float(row.get("x")), to_float(row.get("y")), to_float(row.get("z")))
        systems[sid].stations.append(name)
    for s in systems.values():
        s.stations.sort()
    return systems, stations


def is_jumpable_destination(sys_):
    if sys_.region == POCHVEN_REGION or sys_.id == ZARZAKH_SYSTEM:
        return False
    if sys_.name == "Zarzakh":
        return False
    # Wormhole space / abyssal etc. have region ids >= 11000000
    if sys_.region is not None and sys_.region >= 11000000:
        return False
    return round_security(sys_.security) < 0.5


def is_high_sec(sys_):
    if sys_.region == POCHVEN_REGION or sys_.id == ZARZAKH_SYSTEM or sys_.name == "Zarzakh":
        return False
    if sys_.region is not None and sys_.region >= 11000000:
        return False
    return round_security(sys_.security) >= 0.5


def load_stargates(sde, systems):
    """Return {(from_system_id, to_system_name): (x, y, z)} for stargates."""
    path = None
    for fname in ("mapDenormalize.csv.bz2", "mapDenormalize.csv"):
        cand = os.path.join(sde, fname)
        if os.path.exists(cand):
            path = cand
            break
    if path is None:
        fail(f"Missing SDE file mapDenormalize.csv in {sde}")
    if path.endswith(".bz2"):
        fh = io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
    else:
        fh = open(path, encoding="utf-8", newline="")
    out = {}
    with fh:
        header = next(csv.reader([fh.readline()]))
        idx = {h.strip(): i for i, h in enumerate(header)}
        gi, si = idx["groupID"], idx["solarSystemID"]
        xi, yi, zi, ni = idx["x"], idx["y"], idx["z"], idx["itemName"]
        for line in fh:
            if "Stargate" not in line:
                continue
            row = next(csv.reader([line]))
            if len(row) <= max(gi, si, ni, xi, yi, zi) or to_int(row[gi]) != 10:
                continue
            sid = to_int(row[si])
            name = row[ni]
            m = name.find("(")
            if sid not in systems or m < 0 or not name.endswith(")"):
                continue
            dest = name[m + 1:-1]
            out[(sid, dest)] = (to_float(row[xi]), to_float(row[yi]), to_float(row[zi]))
    return out


def high_sec_entrances(end_sys, gates, stargates):
    """Candidate entrances into high sec for a high-sec destination.

    Returns list of (gate_dist_m, hs_gates, entrance_sys, station, path) where
    path is the gate route [entrance, hs1, ..., end_sys].
    """
    hs_dist = {end_sys.id: 0}
    order = [end_sys]
    i = 0
    while i < len(order):
        cur = order[i]
        i += 1
        for n in gates.get(cur.id, ()):
            if n.id not in hs_dist and is_high_sec(n):
                hs_dist[n.id] = hs_dist[cur.id] + 1
                order.append(n)

    def hs_path(x):
        path = [x]
        while path[-1].id != end_sys.id:
            cur = path[-1]
            nxt = [n for n in gates.get(cur.id, ())
                   if hs_dist.get(n.id) == hs_dist[cur.id] - 1]
            path.append(min(nxt, key=lambda s: s.name))
        return path

    out = []
    for x in order:
        for e in gates.get(x.id, ()):
            if is_high_sec(e) or not e.stations or not is_jumpable_destination(e):
                continue
            gpos = stargates.get((e.id, x.name))
            if gpos is None:
                continue
            path = [e] + hs_path(x)
            for st in e.stations:
                sp = STATION_POS.get(st)
                if sp is None:
                    continue
                gd = math.sqrt(sum((a - b) ** 2 for a, b in zip(sp, gpos)))
                out.append((gd, len(path) - 1, e, st, path))
    return out


def distance(a, b):
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def ceil_eps(v):
    return math.ceil(v - EPS)


def fmt_minutes(m):
    total = max(0, ceil_eps(m))
    return f"{total // 60:02d}:{total % 60:02d}"


def apply_jump(tf, tc, eff):
    """Return (fatigue, cooldown) after a jump starting with fatigue tf, cooldown tc."""
    mult = 1.0 + eff
    if tf <= 0 and tc <= 0:
        new_tf = 10.0 * mult
        new_tc = mult
    else:
        new_tf = max(tf, 10.0) * mult
        new_tc = tf / 10.0
    return min(new_tf, MAX_FATIGUE), min(new_tc, MAX_COOLDOWN)


def load_gates(sde, systems):
    gates = {}
    for row in open_csv(sde, "mapSolarSystemJumps.csv"):
        a = to_int(row.get("fromSolarSystemID"))
        b = to_int(row.get("toSolarSystemID"))
        if a in systems and b in systems and a != b:
            gates.setdefault(a, set()).add(b)
            gates.setdefault(b, set()).add(a)
    return {k: sorted((systems[x] for x in v), key=lambda s: s.name) for k, v in gates.items()}


class Graph:
    def __init__(self, systems, max_range, gates=None):
        self.gates = gates
        self.cands = sorted(
            (s for s in systems.values() if s.stations and is_jumpable_destination(s)),
            key=lambda s: s.id,
        )
        self.range = max_range
        self.cache = {}
        if np is not None:
            self.coords = np.array([[s.x, s.y, s.z] for s in self.cands], dtype=np.float64)

    def neighbors(self, src):
        if src.id in self.cache:
            return self.cache[src.id]
        out = []
        if np is not None and len(self.cands):
            d = np.sqrt(((self.coords - np.array([src.x, src.y, src.z])) ** 2).sum(axis=1))
            for i in np.nonzero(d <= self.range)[0]:
                c = self.cands[int(i)]
                if c.id != src.id:
                    out.append((c, distance(src, c)))
        else:
            for c in self.cands:
                if c.id == src.id:
                    continue
                dd = distance(src, c)
                if dd <= self.range:
                    out.append((c, dd))
        self.cache[src.id] = out
        return out

    def legs(self, src):
        """Return list of (dest, dist, gate_system_or_None) for one undock leg.

        With cloak enabled, a leg may first take a single stargate out of the
        undock system and then jump from the system on the other side.
        Preference: shortest jump, then no gate, then gate system name.
        """
        if self.gates is None:
            return [(c, d, None) for c, d in self.neighbors(src)]
        key = ("legs", src.id)
        if key in self.cache:
            return self.cache[key]
        best = {}
        for c, d in self.neighbors(src):
            best[c.id] = (d, c, None)
        for g in self.gates.get(src.id, ()):
            for c, d in self.neighbors(g):
                if c.id == src.id:
                    continue
                cur = best.get(c.id)
                if (
                    cur is None
                    or d < cur[0] - EPS
                    or (abs(d - cur[0]) <= EPS and cur[2] is not None and g.name < cur[2].name)
                ):
                    best[c.id] = (d, c, g)
        out = [(c, d, g) for d, c, g in best.values()]
        self.cache[key] = out
        return out


def plan(start_sys, end_sys, graph, reduction=90):
    if start_sys.id == end_sys.id:
        return []
    # BFS for layers
    dist = {start_sys.id: 0}
    layers = [[start_sys]]
    found = False
    while layers[-1] and not found:
        nxt = []
        for s in layers[-1]:
            for c, _, _ in graph.legs(s):
                if c.id not in dist:
                    dist[c.id] = len(layers)
                    nxt.append(c)
                    if c.id == end_sys.id:
                        found = True
        layers.append(nxt)
    if not found:
        return None
    k = dist[end_sys.id]
    # Backward pruning: nodes that can reach end in remaining jumps
    useful = {end_sys.id}
    for i in range(k - 1, -1, -1):
        keep = set()
        for s in layers[i]:
            for c, _, _ in graph.legs(s):
                if c.id in useful and dist.get(c.id) == i + 1:
                    keep.add(s.id)
                    break
        useful |= keep
    # Among minimum-jump routes, pick the one with the least total LY
    # (ties broken by lexicographic order of the visited systems). Total LY
    # is additive, so keeping the best label per system per layer is exact.
    # Label: (LY, names_tuple, path)
    labels = {start_sys.id: (0.0, (), [])}
    for i in range(k):
        new_labels = {}
        for s in layers[i]:
            if s.id not in useful or s.id not in labels:
                continue
            LY, names, path = labels[s.id]
            for c, d, g in graph.legs(s):
                if c.id not in useful or dist.get(c.id) != i + 1:
                    continue
                lab = (LY + d, names + (c.name,), path + [(c, d, g)])
                cur = new_labels.get(c.id)
                if cur is None or (lab[0], lab[1]) < (cur[0], cur[1]):
                    new_labels[c.id] = lab
        labels = new_labels
    final = labels.get(end_sys.id)
    if final is None:
        return None
    return final


def parse_args(argv):
    p = argparse.ArgumentParser(description="Plan Jump Freighter routes.")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true",
                   help="Allow one gate hop after each undock before jumping")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates", type=int, default=0,
                   help="Max extra high-sec gates accepted for a closer entrance station")
    a = p.parse_args(argv)
    if a.max_extra_gates < 0:
        p.error("--max-extra-gates must be >= 0")
    if not 5 <= a.range <= 10:
        p.error("--range must be in [5, 10]")
    if not 1 <= a.fuel <= 10000:
        p.error("--fuel must be in [1, 10000]")
    if not 0 <= a.reduction <= 100:
        p.error("--reduction must be in [0, 100]")
    return a


def reachable(start_sys, graph):
    """Map of reachable system id -> minimum number of jumps from start."""
    seen = {start_sys.id: 0}
    queue = [start_sys]
    i = 0
    while i < len(queue):
        s = queue[i]
        i += 1
        for c, _, _ in graph.legs(s):
            if c.id not in seen:
                seen[c.id] = seen[s.id] + 1
                queue.append(c)
    return seen


def simulate(path, factor, fuel):
    tf = tc = 0.0
    waiting = 0.0
    total_ly = 0.0
    total_iso = 0.0
    for idx, (c, d, g) in enumerate(path):
        if idx > 0 and tc > 0:
            waiting += tc
            tf = max(tf - tc, 0.0)
            tc = 0.0
        tf, tc = apply_jump(tf, tc, d * factor)
        total_iso += d * fuel
        total_ly += d
    return tf, tc, waiting, total_ly, total_iso


def main(argv=None):
    args = parse_args(argv)
    if not os.path.isdir(args.sde):
        fail(f"SDE directory not found: {args.sde}")
    systems, stations = load(args.sde)
    if args.start not in stations:
        fail(f"Start station not found: {args.start}")
    if args.end not in stations:
        fail(f"End station not found: {args.end}")
    start_sys = systems[stations[args.start]]
    end_sys = systems[stations[args.end]]
    high_sec = is_high_sec(end_sys)
    if not high_sec and not is_jumpable_destination(end_sys):
        fail(f"End station is not in a valid jump destination system: {args.end}")

    all_gates = None
    if args.cloak or high_sec:
        all_gates = load_gates(args.sde, systems)
    graph = Graph(systems, float(args.range), all_gates if args.cloak else None)
    factor = 1.0 - args.reduction / 100.0

    hs_route = None
    jump_station = args.end
    if high_sec:
        stargates = load_stargates(args.sde, systems)
        cands = high_sec_entrances(end_sys, all_gates, stargates)
        reach = reachable(start_sys, graph)
        cands = [c for c in cands if c[2].id in reach]
        if not cands:
            fail("No route found")
        min_gates = min(c[1] for c in cands)
        cands = [c for c in cands if c[1] <= min_gates + args.max_extra_gates]
        best = None
        if args.max_extra_gates > 0:
            # Extra HS gates only buy a better entrance among the entrances
            # reachable in the fewest jumps (start system counts as 0).
            min_j = min(reach[c[2].id] for c in cands)
            cands = [c for c in cands if reach[c[2].id] == min_j]
            plans = {}
            best_key = None
            for gd, ng, e, st, gpath in cands:
                if e.id not in plans:
                    res = plan(start_sys, e, graph)
                    if res is None:
                        plans[e.id] = None
                    else:
                        jpath = res[2] if res else []
                        _, _, wait, ly, _ = simulate(jpath, factor, args.fuel)
                        plans[e.id] = (jpath, round(wait, 9), round(ly, 9),
                                       tuple(c.name for c, _, _ in jpath))
                pinfo = plans[e.id]
                if pinfo is None:
                    continue
                jpath, wait, ly, jnames = pinfo
                names = jnames + tuple(x.name for x in gpath)
                # Same jump count for all: less waiting, less LY, then the
                # closer entrance gate, fewer HS gates, lexicographic names.
                key = (wait, ly, gd, ng, names, st)
                if best_key is None or key < best_key:
                    best_key = key
                    best = (jpath, st, gpath)
        else:
            cands.sort(key=lambda c: (c[0], c[1], c[2].id, c[3]))
            best_key = None
            group_key = None
            for gd, ng, e, st, gpath in cands:
                if group_key is not None and (gd, ng) != group_key:
                    break
                res = plan(start_sys, e, graph)
                if res is None:
                    continue
                group_key = (gd, ng)
                jpath = res[2] if res else []
                _, _, wait, ly, _ = simulate(jpath, factor, args.fuel)
                names = tuple(c.name for c, _, _ in jpath) + tuple(x.name for x in gpath)
                key = (len(jpath), round(wait, 9), round(ly, 9), names, st)
                if best_key is None or key < best_key:
                    best_key = key
                    best = (jpath, st, gpath)
        if best is None:
            fail("No route found")
        path, jump_station, hs_route = best
    else:
        # --reduction only affects the reported fatigue/cooldown/waiting.
        result = plan(start_sys, end_sys, graph)
        if result is None:
            fail("No route found")
        path = result[2] if result else []

    lines = [f"START: {args.start}"]
    tf = tc = 0.0
    waiting = 0.0
    total_ly = 0.0
    total_iso = 0.0
    prev = start_sys
    for idx, (c, d, g) in enumerate(path):
        if idx > 0 and tc > 0:
            waiting += tc
            tf = max(tf - tc, 0.0)
            tc = 0.0
        tf, tc = apply_jump(tf, tc, d * factor)
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        station = jump_station if idx == len(path) - 1 else c.stations[0]
        lines.append("UNDOCK")
        if g is not None:
            lines.append(
                f"GO: {prev.name} ({format_security(prev.security)}) -> "
                f"{g.name} ({format_security(g.security)})"
            )
        prev = c
        lines.append(f"JUMP {d:.2f} LY: {c.name} ({ceil_eps(iso / 1000.0):,}K isotopes)")
        lines.append(f"DOCK: {station}")
    if hs_route is not None:
        lines.append("UNDOCK")
        lines.append("GO: " + " -> ".join(
            f"{s.name} ({format_security(s.security)})" for s in hs_route))
        lines.append(f"DOCK: {args.end}")
    lines.append("SUMMARY:")
    lines.append(f"  End Cooldown: {fmt_minutes(tc)}")
    lines.append(f"  End Fatigue: {fmt_minutes(tf)}")
    lines.append(f"  Isotopes Used: {ceil_eps(total_iso / 1000.0):,}K")
    lines.append(f"  Time Waiting: {fmt_minutes(waiting)}")
    lines.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
