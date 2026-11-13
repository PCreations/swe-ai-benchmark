#!/usr/bin/env python3
"""Jump Freighter route planner.

Plans a jump route between two stations using the EVE static data export
(bzip2-compressed CSVs), minimising (in order): number of jumps, time spent
waiting for jump cooldown, total light years travelled, and finally the
lexicographic order of the visited systems.
"""
import argparse
import bz2
import csv
import math
import os
import re
import sys
from collections import deque

LY_IN_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION_ID = 10000070
ZARZAKH_SYSTEM_ID = 30100000
ZARZAKH_REGION_ID = 10001000
WORMHOLE_REGION_MIN = 11000000

FATIGUE_CAP = 300.0  # minutes
COOLDOWN_CAP = 30.0  # minutes
EPS = 1e-9


class PlannerError(Exception):
    pass


# ---------------------------------------------------------------------------
# SDE loading
# ---------------------------------------------------------------------------

def _open_csv(sde_dir, base):
    for name in (base + ".csv.bz2", base + ".csv"):
        path = os.path.join(sde_dir, name)
        if os.path.isfile(path):
            if name.endswith(".bz2"):
                return bz2.open(path, "rt", encoding="utf-8", newline="")
            return open(path, "rt", encoding="utf-8", newline="")
    raise PlannerError(f"missing SDE file {base}.csv.bz2 in {sde_dir}")


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_systems(sde_dir):
    systems = {}
    with _open_csv(sde_dir, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
                rid = int(row["regionID"])
            except (TypeError, ValueError):
                continue
            x, y, z = _float(row["x"]), _float(row["y"]), _float(row["z"])
            sec = _float(row["security"])
            if x is None or y is None or z is None or sec is None:
                continue
            systems[sid] = {
                "id": sid,
                "name": row["solarSystemName"],
                "region": rid,
                "security": sec,
                "pos": (x / LY_IN_METERS, y / LY_IN_METERS, z / LY_IN_METERS),
            }
    return systems


def load_stations(sde_dir):
    stations = {}
    station_pos.clear()
    with _open_csv(sde_dir, "staStations") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
            except (TypeError, ValueError):
                continue
            name = row["stationName"]
            if name:
                stations[name] = sid
                x, y, z = _float(row.get("x")), _float(row.get("y")), _float(row.get("z"))
                if x is not None and y is not None and z is not None:
                    station_pos[name] = (x, y, z)
    return stations


def load_stargates(sde_dir, systems):
    """(from system id, to system id) -> in-system position of the stargate."""
    by_name = {s["name"]: sid for sid, s in systems.items()}
    result = {}
    with _open_csv(sde_dir, "mapDenormalize") as fh:
        header = next(csv.reader([fh.readline()]))
        idx = {k: i for i, k in enumerate(header)}
        gi = idx["groupID"]
        for line in fh:
            parts = line.split(",", gi + 1)
            if len(parts) <= gi or parts[gi] != "10":
                continue
            row = next(csv.reader([line]))
            try:
                a = int(row[idx["solarSystemID"]])
            except (TypeError, ValueError):
                continue
            name = row[idx["itemName"]]
            m = re.match(r"^Stargate \((.*)\)\s*$", name)
            if not m or m.group(1) not in by_name:
                continue
            x, y, z = (_float(row[idx[k]]) for k in ("x", "y", "z"))
            if x is None or y is None or z is None:
                continue
            result[(a, by_name[m.group(1)])] = (x, y, z)
    return result


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def rounded_security(sec):
    return math.floor(sec * 10 + 0.5) / 10


def is_high_sec(system):
    return rounded_security(system["security"]) >= 0.5


def is_restricted(system):
    """Systems a jump freighter cannot jump *into*."""
    if is_high_sec(system):
        return True
    if system["region"] == POCHVEN_REGION_ID:
        return True
    if system["id"] == ZARZAKH_SYSTEM_ID or system["region"] == ZARZAKH_REGION_ID:
        return True
    if system["region"] >= WORMHOLE_REGION_MIN:
        return True
    return False


def distance(a, b):
    pa, pb = a["pos"], b["pos"]
    return math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + (pa[2] - pb[2]) ** 2)


def apply_jump(fatigue, cooldown, dist, reduction):
    """Return (fatigue, cooldown) right after a jump of `dist` LY."""
    eff = dist * (100 - reduction) / 100.0
    if fatigue <= 0 and cooldown <= 0:
        new_f = 10.0 * (1 + eff)
        new_c = 1 + eff
    else:
        new_f = max(fatigue, 10.0) * (1 + eff)
        new_c = fatigue / 10.0
    new_f = max(0.0, min(new_f, FATIGUE_CAP))
    new_c = max(0.0, min(new_c, COOLDOWN_CAP))
    return new_f, new_c


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------

def build_neighbors(nodes, systems, max_range):
    """Neighbour lists (sid -> list of (sid, dist)) within max_range LY."""
    ids = sorted(nodes, key=lambda s: systems[s]["pos"][0])
    xs = [systems[s]["pos"][0] for s in ids]
    neighbors = {s: [] for s in ids}
    n = len(ids)
    for i in range(n):
        a = systems[ids[i]]
        xa = xs[i]
        j = i + 1
        while j < n and xs[j] - xa <= max_range:
            b = systems[ids[j]]
            d = distance(a, b)
            if d <= max_range:
                neighbors[ids[i]].append((ids[j], d))
                neighbors[ids[j]].append((ids[i], d))
            j += 1
    return neighbors


def load_gates(sde_dir, systems):
    """System id -> sorted list of system ids reachable through a stargate."""
    gates = {}
    with _open_csv(sde_dir, "mapSolarSystemJumps") as fh:
        for row in csv.DictReader(fh):
            try:
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
            except (TypeError, ValueError, KeyError):
                continue
            if a == b or a not in systems or b not in systems:
                continue
            gates.setdefault(a, set()).add(b)
            gates.setdefault(b, set()).add(a)
    return {k: sorted(v) for k, v in gates.items()}


def build_cloak_neighbors(nodes, targets, systems, max_range, gates):
    """Directed neighbour lists (sid -> list of (sid, dist, via)).

    From a docked system u the ship may either jump directly or first take a
    single stargate to an adjacent system g and jump from there (via=g).  For
    every (u, v) pair only the shortest option is kept (direct preferred on
    ties, then the gate system with the smallest name)."""
    cell = float(max_range)
    grid = {}
    for t in targets:
        p = systems[t]["pos"]
        key = (math.floor(p[0] / cell), math.floor(p[1] / cell), math.floor(p[2] / cell))
        grid.setdefault(key, []).append(t)

    def in_range(origin):
        o = systems[origin]
        p = o["pos"]
        cx, cy, cz = (math.floor(p[0] / cell), math.floor(p[1] / cell), math.floor(p[2] / cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for t in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        if t == origin:
                            continue
                        d = distance(o, systems[t])
                        if d <= max_range:
                            yield t, d

    neighbors = {}
    for u in nodes:
        best = {}
        origins = [(None, u)] + sorted(((systems[g]["name"], g) for g in gates.get(u, ())))
        for gname, origin in origins:
            via = None if gname is None else origin
            for v, d in in_range(origin):
                if v == u:
                    continue
                cur = best.get(v)
                if cur is None or d < cur[0] - EPS:
                    best[v] = (d, via)
        neighbors[u] = [(v, d, via) for v, (d, via) in best.items()]
    return neighbors


def bfs(neighbors, source, allowed_targets):
    dist = {source: 0}
    q = deque([source])
    while q:
        u = q.popleft()
        for v, *_ in neighbors.get(u, ()):
            if v not in dist and v in allowed_targets:
                dist[v] = dist[u] + 1
                q.append(v)
    return dist


def dominates(a, b):
    """Label a = (wait, fatigue, ly, names, ...) dominates label b."""
    if a[0] <= b[0] + EPS and a[1] <= b[1] + EPS and a[2] <= b[2] + EPS:
        strictly = a[0] < b[0] - EPS or a[1] < b[1] - EPS or a[2] < b[2] - EPS
        return strictly or a[3] <= b[3]
    return False


def plan(systems, start_sys, end_sys, max_range, reduction, gates=None):
    if start_sys == end_sys:
        return []
    # Destination systems: must contain a station and be jumpable into.
    targets = {sid for sid in station_systems if not is_restricted(systems[sid])}
    nodes = set(targets)
    nodes.add(start_sys)
    if gates is None:
        sym = build_neighbors(nodes, systems, max_range)
        neighbors = {u: [(v, d, None) for v, d in lst] for u, lst in sym.items()}
    else:
        neighbors = build_cloak_neighbors(nodes, targets, systems, max_range, gates)
    reverse = {u: [] for u in neighbors}
    for u, lst in neighbors.items():
        for v, d, via in lst:
            reverse.setdefault(v, []).append((u, d, via))

    ds = bfs(neighbors, start_sys, targets)
    if end_sys not in ds:
        raise PlannerError("no route found between start and end")
    # BFS backwards from the end; any node may be a predecessor if it is a
    # target (or the start), which is the same set as `nodes`.
    de = bfs(reverse, end_sys, nodes)
    total = ds[end_sys]

    layers = [[] for _ in range(total + 1)]
    for sid, k in ds.items():
        if de.get(sid, math.inf) + k == total:
            layers[k].append(sid)

    # label: (wait, fatigue, ly, names_tuple, cooldown, path_ids)
    labels = {start_sys: [(0.0, 0.0, 0.0, (), 0.0, ())]}
    for k in range(1, total + 1):
        layer_set = set(layers[k])
        new_labels = {}
        for u, ulabels in labels.items():
            for v, d, via in neighbors[u]:
                if v not in layer_set:
                    continue
                vname = systems[v]["name"]
                for wait, fat, ly, names, cd, path in ulabels:
                    # wait out remaining cooldown (fatigue decays meanwhile)
                    f_pre = max(0.0, fat - cd)
                    w = wait + cd
                    nf, nc = apply_jump(f_pre, 0.0, d, reduction)
                    lab = (w, nf, ly + d, names + (vname,), nc, path + ((v, d, via),))
                    lst = new_labels.setdefault(v, [])
                    if any(dominates(o, lab) for o in lst):
                        continue
                    lst[:] = [o for o in lst if not dominates(lab, o)]
                    lst.append(lab)
        labels = new_labels

    # Waiting time is compared at the reported resolution (ceiling minutes).
    # Dominance pruning on raw values above stays valid because the ceiling
    # is monotone.
    best = min(labels[end_sys], key=lambda l: (ceil_minutes(l[0]), l[2], l[3]))
    return best


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def ceil_minutes(value):
    return int(math.ceil(value - EPS)) if value > EPS else 0


def fmt_minutes(value):
    total = ceil_minutes(value)
    return f"{total // 60:02d}:{total % 60:02d}"


def fmt_isotopes(amount):
    k = int(math.ceil(amount / 1000.0 - EPS)) if amount > EPS else 0
    return f"{k:,}K"


def parse_args(argv):
    p = argparse.ArgumentParser(description="Plan Jump Freighter routes.")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10, dest="range_")
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true",
                   help="allow taking one stargate after each undock before jumping")
    p.add_argument("--max-extra-gates", "-gates", type=int, default=0, dest="max_extra_gates",
                   help="extra high sec gates allowed for a station closer to the entrance gate")
    args = p.parse_args(argv)
    if not 5 <= args.range_ <= 10:
        p.error("--range must be an integer in [5, 10]")
    if not 1 <= args.fuel <= 10000:
        p.error("--fuel must be an integer in [1, 10000]")
    if not 0 <= args.reduction <= 100:
        p.error("--reduction must be an integer in [0, 100]")
    if args.max_extra_gates < 0:
        p.error("--max-extra-gates must be a non-negative integer")
    return args


station_systems = {}
station_pos = {}


def highsec_options(systems, gates, stargates, dest, max_extra):
    """Candidate ways into high sec destination `dest`.

    Returns a list of (warp_dist, hs_gates, entrance_sid, station, chain) where
    chain is the list of system ids from the entrance to `dest`."""
    # BFS over high sec systems from the destination.
    hs_dist = {dest: 0}
    order = [dest]
    q = deque([dest])
    while q:
        u = q.popleft()
        for v in gates.get(u, ()):
            if v not in hs_dist and is_high_sec(systems[v]):
                hs_dist[v] = hs_dist[u] + 1
                order.append(v)
                q.append(v)
    # Lexicographically smallest shortest chain (by names) from h to dest.
    chain = {dest: (dest,)}
    names = {dest: (systems[dest]["name"],)}
    for h in order[1:]:
        best = None
        for n in gates.get(h, ()):
            if hs_dist.get(n) == hs_dist[h] - 1 and n in names:
                if best is None or names[n] < names[best]:
                    best = n
        chain[h] = (h,) + chain[best]
        names[h] = (systems[h]["name"],) + names[best]

    options = []
    for e, st_names in station_systems.items():
        if is_restricted(systems[e]) or is_high_sec(systems[e]):
            continue
        for h in gates.get(e, ()):
            if h not in hs_dist:
                continue
            gpos = stargates.get((e, h))
            best = None
            for st in st_names:
                spos = station_pos.get(st)
                if gpos is None or spos is None:
                    d = math.inf
                else:
                    d = math.dist(gpos, spos)
                if best is None or (d, st) < best:
                    best = (d, st)
            options.append((best[0], hs_dist[h] + 1, e, best[1], (e,) + chain[h],
                            tuple(systems[x]["name"] for x in (e,) + chain[h])))
    if not options:
        return []
    min_g = min(o[1] for o in options)
    options = [o for o in options if o[1] <= min_g + max_extra]
    options.sort(key=lambda o: (o[0], o[1], o[5]))
    return options


def plan_highsec(systems, start_sys, end_sys, max_range, reduction, gates,
                 cloak_gates, stargates, max_extra):
    options = highsec_options(systems, gates, stargates, end_sys, max_extra)
    i = 0
    while i < len(options):
        key = options[i][:2]
        group = []
        while i < len(options) and options[i][:2] == key:
            group.append(options[i])
            i += 1
        found = []
        for opt in group:
            try:
                best = plan(systems, start_sys, opt[2], max_range, reduction, cloak_gates)
            except PlannerError:
                continue
            if not best:
                best = (0.0, 0.0, 0.0, (), 0.0, ())
            found.append(((len(best[5]), ceil_minutes(best[0]), best[2],
                           best[3] + opt[5]), best, opt))
        if found:
            found.sort(key=lambda f: f[0])
            return found[0][1], found[0][2]
    raise PlannerError("no route found between start and end")


def main(argv=None):
    args = parse_args(argv)
    try:
        systems = load_systems(args.sde)
        stations = load_stations(args.sde)
        # system id -> sorted station names (only systems we know about)
        station_systems.clear()
        for name, sid in stations.items():
            if sid in systems:
                station_systems.setdefault(sid, []).append(name)
        for lst in station_systems.values():
            lst.sort()

        if args.start not in stations or stations[args.start] not in systems:
            raise PlannerError(f"unknown start station: {args.start}")
        if args.end not in stations or stations[args.end] not in systems:
            raise PlannerError(f"unknown end station: {args.end}")
        start_sys = stations[args.start]
        end_sys = stations[args.end]
        end_hs = is_high_sec(systems[end_sys])
        if end_hs:
            esys = systems[end_sys]
            if (esys["region"] == POCHVEN_REGION_ID or esys["id"] == ZARZAKH_SYSTEM_ID
                    or esys["region"] in (ZARZAKH_REGION_ID,)
                    or esys["region"] >= WORMHOLE_REGION_MIN):
                end_hs = False
        if not end_hs and is_restricted(systems[end_sys]):
            raise PlannerError(
                f"end station {args.end} is in a system that cannot be jumped to "
                "(pochven, zarzakh or wormhole space)")

        all_gates = load_gates(args.sde, systems) if (args.cloak or end_hs) else None
        gates = all_gates if args.cloak else None
        entry = None
        if end_hs:
            stargates = load_stargates(args.sde, systems)
            best, entry = plan_highsec(systems, start_sys, end_sys, args.range_,
                                       args.reduction, all_gates, gates, stargates,
                                       args.max_extra_gates)
        else:
            best = plan(systems, start_sys, end_sys, args.range_, args.reduction, gates)
    except PlannerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = [f"START: {args.start}"]
    fatigue = cooldown = waiting = total_ly = 0.0
    total_iso = 0.0
    path = best[5] if best else ()
    prev = start_sys
    for i, (sid, d, via) in enumerate(path):
        if i > 0:
            waiting += cooldown
            fatigue = max(0.0, fatigue - cooldown)
            cooldown = 0.0
        fatigue, cooldown = apply_jump(fatigue, cooldown, d, args.reduction)
        iso = args.fuel * d
        total_iso += iso
        total_ly += d
        if i < len(path) - 1:
            dock = station_systems[sid][0]
        else:
            dock = entry[3] if entry is not None else args.end
        out.append("UNDOCK")
        if via is not None:
            a, b = systems[prev], systems[via]
            out.append(f"GO: {a['name']} ({rounded_security(a['security']):.1f}) -> "
                       f"{b['name']} ({rounded_security(b['security']):.1f})")
        out.append(f"JUMP {d:.2f} LY: {systems[sid]['name']} ({fmt_isotopes(iso)} isotopes)")
        out.append(f"DOCK: {dock}")
        prev = sid
    if entry is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{systems[x]['name']} ({rounded_security(systems[x]['security']):.1f})"
            for x in entry[4]))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_minutes(cooldown)}")
    out.append(f"  End Fatigue: {fmt_minutes(fatigue)}")
    out.append(f"  Isotopes Used: {fmt_isotopes(total_iso)}")
    out.append(f"  Time Waiting: {fmt_minutes(waiting)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
