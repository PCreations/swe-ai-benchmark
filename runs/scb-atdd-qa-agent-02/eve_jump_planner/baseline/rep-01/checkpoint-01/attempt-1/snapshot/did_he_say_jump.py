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
        new_tc = max(mult, tf / 10.0)
    return min(new_tf, MAX_FATIGUE), min(new_tc, MAX_COOLDOWN)


class Graph:
    def __init__(self, systems, max_range):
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


def plan(start_sys, end_sys, graph, reduction):
    factor = 1.0 - reduction / 100.0
    if start_sys.id == end_sys.id:
        return []
    # BFS for layers
    dist = {start_sys.id: 0}
    layers = [[start_sys]]
    found = False
    while layers[-1] and not found:
        nxt = []
        for s in layers[-1]:
            for c, _ in graph.neighbors(s):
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
            for c, _ in graph.neighbors(s):
                if c.id in useful and dist.get(c.id) == i + 1:
                    keep.add(s.id)
                    break
        useful |= keep
    # Label: (W, F, LY, names_tuple, tf, tc, path)
    # W = total waiting incl. pending cooldown, F = fatigue at next-jump time
    labels = {start_sys.id: [(0.0, 0.0, 0.0, (), 0.0, 0.0, [])]}
    for i in range(k):
        new_labels = {}
        for s in layers[i]:
            if s.id not in useful or s.id not in labels:
                continue
            for (W, F, LY, names, tf, tc, path) in labels[s.id]:
                for c, d in graph.neighbors(s):
                    if c.id not in useful or dist.get(c.id) != i + 1:
                        continue
                    pre_tf = F
                    pre_tc = 0.0
                    if i == 0:
                        pre_tf, pre_tc = 0.0, 0.0
                    ntf, ntc = apply_jump(pre_tf, pre_tc, d * factor)
                    lab = (
                        W + ntc if i + 1 < k else W,
                        max(ntf - ntc, 0.0) if i + 1 < k else ntf,
                        LY + d,
                        names + (c.name,),
                        ntf,
                        ntc,
                        path + [(c, d, W)],
                    )
                    new_labels.setdefault(c.id, []).append(lab)
        for cid, labs in new_labels.items():
            labels[cid] = prune(labs)
        labels = {cid: labs for cid, labs in labels.items() if dist.get(cid) == i + 1}
    final = labels.get(end_sys.id)
    if not final:
        return None
    best = min(final, key=lambda l: (max(0, ceil_eps(l[0])), l[2], l[3]))
    return best


def prune(labs):
    labs.sort(key=lambda l: (l[0], l[1], l[2], l[3]))
    kept = []
    for l in labs:
        dominated = False
        for o in kept:
            if o[0] <= l[0] + EPS and o[1] <= l[1] + EPS and o[2] <= l[2] + EPS:
                dominated = True
                break
        if not dominated:
            kept.append(l)
    return kept


def parse_args(argv):
    p = argparse.ArgumentParser(description="Plan Jump Freighter routes.")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    a = p.parse_args(argv)
    if not 5 <= a.range <= 10:
        p.error("--range must be in [5, 10]")
    if not 1 <= a.fuel <= 10000:
        p.error("--fuel must be in [1, 10000]")
    if not 0 <= a.reduction <= 100:
        p.error("--reduction must be in [0, 100]")
    return a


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
    if not is_jumpable_destination(end_sys):
        fail(f"End station is not in a valid jump destination system: {args.end}")

    graph = Graph(systems, float(args.range))
    result = plan(start_sys, end_sys, graph, args.reduction)
    if result is None:
        fail("No route found")

    factor = 1.0 - args.reduction / 100.0
    lines = [f"START: {args.start}"]
    tf = tc = 0.0
    waiting = 0.0
    total_ly = 0.0
    total_iso = 0.0
    path = result[6] if result else []
    for idx, (c, d, _) in enumerate(path):
        if idx > 0 and tc > 0:
            waiting += tc
            tf = max(tf - tc, 0.0)
            tc = 0.0
        tf, tc = apply_jump(tf, tc, d * factor)
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        station = args.end if idx == len(path) - 1 else c.stations[0]
        lines.append("UNDOCK")
        lines.append(f"JUMP {d:.2f} LY: {c.name} ({ceil_eps(iso / 1000.0):,}K isotopes)")
        lines.append(f"DOCK: {station}")
    lines.append("SUMMARY:")
    lines.append(f"  End Cooldown: {fmt_minutes(tc)}")
    lines.append(f"  End Fatigue: {fmt_minutes(tf)}")
    lines.append(f"  Isotopes Used: {ceil_eps(total_iso / 1000.0):,}K")
    lines.append(f"  Time Waiting: {fmt_minutes(waiting)}")
    lines.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
