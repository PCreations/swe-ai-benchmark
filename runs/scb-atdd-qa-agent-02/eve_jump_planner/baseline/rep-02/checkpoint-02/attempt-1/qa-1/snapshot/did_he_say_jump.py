#!/usr/bin/env python3
"""Jump Freighter logistics run planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque

import numpy as np

LY_M = 9_460_730_472_580_800.0
POCHVEN_REGION = 10000070
ZARZAKH_SYSTEM = 30100000
EPS = 1e-9

FATIGUE_CAP = 300.0
COOLDOWN_CAP = 30.0


def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde, name):
    path = os.path.join(sde, name + ".csv.bz2")
    if not os.path.exists(path):
        plain = os.path.join(sde, name + ".csv")
        if os.path.exists(plain):
            return open(plain, newline="", encoding="utf-8")
        die(f"missing SDE file {path}")
    return bz2.open(path, "rt", newline="", encoding="utf-8")


def rounded_security(sec):
    return math.floor(sec * 10 + 0.5) / 10


def format_security(sec):
    r = rounded_security(sec)
    if r == 0 and sec < 0:
        return "-0.0"
    return f"{r:.1f}"


class System:
    __slots__ = ("id", "name", "region", "x", "y", "z", "security")

    def __init__(self, sid, name, region, x, y, z, security):
        self.id = sid
        self.name = name
        self.region = region
        self.x = x
        self.y = y
        self.z = z
        self.security = security

    @property
    def is_highsec(self):
        return rounded_security(self.security) >= 0.5

    @property
    def is_kspace(self):
        return self.region < 11000000

    @property
    def can_jump_into(self):
        return (self.is_kspace and not self.is_highsec
                and self.region != POCHVEN_REGION
                and self.id != ZARZAKH_SYSTEM)


def load_sde(sde):
    systems = {}
    with open_csv(sde, "mapSolarSystems") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
                systems[sid] = System(
                    sid, row["solarSystemName"], int(row["regionID"]),
                    float(row["x"]) / LY_M, float(row["y"]) / LY_M,
                    float(row["z"]) / LY_M, float(row["security"]))
            except (ValueError, KeyError):
                continue
    stations = {}  # name -> (stationID, systemID)
    with open_csv(sde, "staStations") as fh:
        for row in csv.DictReader(fh):
            try:
                stations[row["stationName"]] = (int(row["stationID"]),
                                                int(row["solarSystemID"]))
            except (ValueError, KeyError):
                continue
    return systems, stations


def load_gates(sde):
    """Return systemID -> set of systemIDs connected by a stargate."""
    gates = {}
    with open_csv(sde, "mapSolarSystemJumps") as fh:
        for row in csv.DictReader(fh):
            try:
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
            except (ValueError, KeyError):
                continue
            gates.setdefault(a, set()).add(b)
            gates.setdefault(b, set()).add(a)
    return gates


def fmt_time(minutes):
    m = max(0, math.ceil(minutes - EPS))
    return f"{m // 60:02d}:{m % 60:02d}"


def ceil_k(isotopes):
    return math.ceil(isotopes / 1000.0 - EPS)


def jump_step(fatigue, cooldown, eff):
    """Return (fatigue, cooldown) after a jump; uses pre-jump fatigue."""
    if fatigue <= 0 and cooldown <= 0:
        new_f = 10.0 * (1.0 + eff)
        new_c = 1.0 + eff
    else:
        new_f = max(fatigue, 10.0) * (1.0 + eff)
        new_c = fatigue / 10.0
    new_f = min(max(new_f, 0.0), FATIGUE_CAP)
    new_c = min(max(new_c, 0.0), COOLDOWN_CAP)
    return new_f, new_c


LY_TIE = 0.01  # Total LY is compared as displayed (2 decimals)


def dominates(a, b):
    """True if label a can never end up worse than label b.

    Total LY is ranked at 2-decimal precision, so a shorter prefix only
    dominates outright if it is shorter by at least the display step
    (LY is ranked first); otherwise waiting state and name ordering must
    also favour a.
    """
    if a[1] <= b[1] - LY_TIE - EPS:
        return True
    return (a[1] <= b[1] + EPS and a[0] <= b[0] + EPS and a[2] <= b[2] + EPS
            and a[3] <= b[3] + EPS and a[4] <= b[4])


def insert_label(lst, new):
    for lab in lst:
        if dominates(lab, new):
            return
    lst[:] = [lab for lab in lst if not dominates(new, lab)]
    lst.append(new)


ROUTING_REDUCTION = 90  # routes are ranked as if the default reduction applied


def plan(si, ei, nodes, coords, rng, reduction=ROUTING_REDUCTION,
         origins=None):
    """Return the best route as a list of legs (origin, node_index), or None.

    ``origins`` is a list of (owner_node_index, System) pairs: the systems a
    jump may start from after undocking in the owner node. Without --cloak
    the only origin of a node is the node itself; with --cloak every system
    one stargate away is an origin too. ``origin`` in each returned leg is
    the System the jump started from.
    """
    n = len(nodes)
    if si == ei:
        return []
    if origins is None:
        origins = [(i, s) for i, s in enumerate(nodes)]
    o_owner = np.array([o for o, _ in origins], dtype=np.int64)
    o_sys = [s for _, s in origins]
    o_coords = np.array([[s.x, s.y, s.z] for s in o_sys], dtype=np.float64)
    by_owner = [[] for _ in range(n)]
    for oi, ow in enumerate(o_owner):
        by_owner[int(ow)].append(oi)
    cache = {}

    def dists_from(oi):
        d = cache.get(oi)
        if d is None:
            diff = coords - o_coords[oi]
            d = np.sqrt((diff * diff).sum(axis=1))
            cache[oi] = d
        return d

    jumpable = np.array([s.can_jump_into for s in nodes])

    # BFS backwards from the end over landable systems.
    dist_end = np.full(n, -1, dtype=np.int64)
    dist_end[ei] = 0
    q = deque([ei])
    while q and dist_end[si] < 0:
        v = q.popleft()
        diff = o_coords - coords[v]
        d = np.sqrt((diff * diff).sum(axis=1))
        for u in np.unique(o_owner[d <= rng]):
            u = int(u)
            if dist_end[u] >= 0:
                continue
            if u == si:
                dist_end[u] = dist_end[v] + 1
            elif jumpable[u]:
                dist_end[u] = dist_end[v] + 1
                q.append(u)
    if dist_end[si] < 0:
        return None

    factor = (100 - reduction) / 100.0
    # label: (wait, ly, fatigue, cooldown, path_names, legs)
    labels = {si: [(0.0, 0.0, 0.0, 0.0, (), ())]}
    for _ in range(int(dist_end[si])):
        new_labels = {}
        for u, lab_list in labels.items():
            target = dist_end[u] - 1
            for oi in by_owner[u]:
                osys = o_sys[oi]
                gate = "" if osys.id == nodes[u].id else osys.name
                d = dists_from(oi)
                for v in np.nonzero((d <= rng) & (dist_end == target)
                                    & jumpable)[0]:
                    v = int(v)
                    if nodes[v].id == osys.id:
                        continue
                    dl = float(d[v])
                    eff = dl * factor
                    key = (nodes[v].name, gate)
                    bucket = new_labels.setdefault(v, [])
                    for wait, ly, fat, cd, pnames, legs in lab_list:
                        f0 = max(fat - cd, 0.0)
                        nf, nc = jump_step(f0, 0.0, eff)
                        insert_label(bucket, (wait + cd, ly + dl, nf, nc,
                                              pnames + (key,),
                                              legs + ((osys, v),)))
        labels = new_labels
    final = labels.get(ei)
    if not final:
        return None
    # Ranking among min-jump routes: Total LY as displayed (2 decimals),
    # then waiting (whole minutes, default-reduction model), then the
    # alphabetical order of the systems visited.
    best = min(final, key=lambda l: (round(l[1], 2), math.ceil(l[0] - EPS),
                                     l[4]))
    return list(best[5])


def main(argv=None):
    p = argparse.ArgumentParser(description="Jump Freighter route planner")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int, default=10)
    p.add_argument("--fuel", type=int, default=10000)
    p.add_argument("--reduction", type=int, default=90)
    p.add_argument("--cloak", action="store_true",
                   help="allow one gate before each jump (gate-cloak trick)")
    args = p.parse_args(argv)

    if not 5 <= args.range <= 10:
        die("--range must be an integer in [5, 10]")
    if not 1 <= args.fuel <= 10000:
        die("--fuel must be an integer in [1, 10000]")
    if not 0 <= args.reduction <= 100:
        die("--reduction must be an integer in [0, 100]")
    if not os.path.isdir(args.sde):
        die(f"SDE directory not found: {args.sde}")

    systems, stations = load_sde(args.sde)
    if args.start not in stations:
        die(f"start station not found: {args.start}")
    if args.end not in stations:
        die(f"end station not found: {args.end}")
    start_sys = systems.get(stations[args.start][1])
    end_sys = systems.get(stations[args.end][1])
    if start_sys is None or end_sys is None:
        die("station system not found")
    if not end_sys.can_jump_into:
        die("end station must not be in high security, pochven, or zarzakh")

    # Docking station per system for midpoints: alphabetically first name.
    sys_station = {}
    for name, (stid, sid) in stations.items():
        cur = sys_station.get(sid)
        if cur is None or name < cur[1]:
            sys_station[sid] = (stid, name)

    node_ids = {sid for sid in sys_station
                if sid in systems and systems[sid].can_jump_into}
    node_ids.update((start_sys.id, end_sys.id))
    nodes = sorted((systems[s] for s in node_ids), key=lambda s: s.id)
    idx_of = {s.id: i for i, s in enumerate(nodes)}
    coords = np.array([[s.x, s.y, s.z] for s in nodes], dtype=np.float64)

    origins = None
    if args.cloak:
        gates = load_gates(args.sde)
        origins = []
        for i, s in enumerate(nodes):
            origins.append((i, s))
            for g in sorted(gates.get(s.id, ())):
                if g in systems:
                    origins.append((i, systems[g]))

    route = plan(idx_of[start_sys.id], idx_of[end_sys.id], nodes, coords,
                 args.range, ROUTING_REDUCTION, origins)
    if route is None:
        die("no route found")

    factor = (100 - args.reduction) / 100.0
    out = [f"START: {args.start}"]
    fatigue = cooldown = 0.0
    waiting = total_ly = total_iso = 0.0
    prev = start_sys
    for k, (osys, vi) in enumerate(route, start=1):
        b = nodes[vi]
        diff = coords[vi] - np.array([osys.x, osys.y, osys.z])
        d = float(np.sqrt((diff * diff).sum()))
        if cooldown > 0:
            waiting += cooldown
            fatigue = max(fatigue - cooldown, 0.0)
            cooldown = 0.0
        fatigue, cooldown = jump_step(fatigue, cooldown, d * factor)
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        dock = args.end if k == len(route) else sys_station[b.id][1]
        out.append("UNDOCK")
        if osys.id != prev.id:
            out.append(f"GO: {prev.name} ({format_security(prev.security)})"
                       f" -> {osys.name} ({format_security(osys.security)})")
        prev = b
        out.append(f"JUMP {d:.2f} LY: {b.name} ({ceil_k(iso):,}K isotopes)")
        out.append(f"DOCK: {dock}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(cooldown)}")
    out.append(f"  End Fatigue: {fmt_time(fatigue)}")
    out.append(f"  Isotopes Used: {ceil_k(total_iso):,}K")
    out.append(f"  Time Waiting: {fmt_time(waiting)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
