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
    by_system = defaultdict(list)
    with _open_csv(sde, "staStations") as fh:
        for row in csv.DictReader(fh):
            sid = _int(row.get("solarSystemID"))
            name = row.get("stationName")
            if sid is None or not name or sid not in systems:
                continue
            stations[name] = sid
            by_system[sid].append(name)
    for lst in by_system.values():
        lst.sort()
    return systems, stations, by_system


def rounded_security(sec: float) -> float:
    return math.floor(sec * 10 + 0.5) / 10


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


def plan(systems, by_system, start_sid, end_sid, rng):
    if start_sid == end_sid:
        raise PlanError("start and end are in the same system")
    nodes = {sid for sid in by_system if is_jumpable(systems[sid], sid)}
    positions = {sid: systems[sid]["pos"] for sid in nodes}
    grid = Grid(positions, float(rng))

    def bfs(src):
        dist = {src: 0}
        frontier = [src]
        while frontier:
            nxt = []
            for u in frontier:
                for v, _ in grid.neighbors(systems[u]["pos"], rng):
                    if v not in dist:
                        dist[v] = dist[u] + 1
                        nxt.append(v)
            frontier = nxt
        return dist

    ds = bfs(start_sid)
    if end_sid not in ds:
        raise PlanError("no route found within jump range")
    de = bfs(end_sid)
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
            succ[u] = [(v, d) for v, d in grid.neighbors(systems[u]["pos"], rng)
                       if ds.get(v) == k + 1 and de.get(v) == total - k - 1]

    # best[v] = (min LY to end, system names of that completion) in min jumps.
    best = {end_sid: (0.0, ())}
    for k in range(total - 1, -1, -1):
        for u in layers[k]:
            opts = [(best[v][0] + d, (systems[v]["name"],) + best[v][1])
                    for v, d in succ[u] if v in best]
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
    for _ in range(total):
        cands = []
        for v, d in succ[u]:
            if v not in best:
                continue
            _w, ntf, ntc = jump_step(tf, tc, d, ROUTE_REDUCTION)
            cands.append((ceil_minutes(ntc), ly + d + best[v][0],
                          (systems[v]["name"],) + best[v][1], v, d))
        if not cands:
            raise PlanError("no route found")
        c = min(cands, key=lambda c: c[:3])
        _w, tf, tc = jump_step(tf, tc, c[4], ROUTE_REDUCTION)
        u = c[3]
        ly += c[4]
        path.append(u)
        dists.append(c[4])
    return path, dists


def simulate(dists, reduction):
    wait = tf = tc = 0.0
    for d in dists:
        w, tf, tc = jump_step(tf, tc, d, reduction)
        wait += w
    return wait, tf, tc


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
    args = ap.parse_args(argv)

    try:
        systems, stations, by_system = load_sde(Path(args.sde))
        if args.start not in stations:
            raise PlanError(f"start is not a known station: {args.start}")
        if args.end not in stations:
            raise PlanError(f"end is not a known station: {args.end}")
        start_sid = stations[args.start]
        end_sid = stations[args.end]
        if not is_jumpable(systems[end_sid], end_sid):
            raise PlanError("end station must not be in high sec, pochven, or zarzakh")
        path, dists = plan(systems, by_system, start_sid, end_sid, args.range)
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
        out.append(f"JUMP {d:.2f} LY: {systems[sid]['name']} ({iso_k:,}K isotopes)")
        dock = args.end if i == len(dists) - 1 else by_system[sid][0]
        out.append(f"DOCK: {dock}")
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
