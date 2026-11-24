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


def dominates_strict(a, b):
    """Component-wise dominance (valid for any ranking order)."""
    return (a[0] <= b[0] + EPS and a[1] <= b[1] + EPS and a[2] <= b[2] + EPS
            and a[3] <= b[3] + EPS and a[4] <= b[4])


def insert_label_strict(lst, new):
    for lab in lst:
        if dominates_strict(lab, new):
            return
    lst[:] = [lab for lab in lst if not dominates_strict(new, lab)]
    lst.append(new)


ROUTING_REDUCTION = 90  # routes are ranked as if the default reduction applied


def plan(si, ei, nodes, coords, rng, reduction=ROUTING_REDUCTION,
         origins=None, wait_first=False, return_label=False):
    """Return the best route as a list of legs (origin, node_index), or None.

    ``origins`` is a list of (owner_node_index, System) pairs: the systems a
    jump may start from after undocking in the owner node. Without --cloak
    the only origin of a node is the node itself; with --cloak every system
    one stargate away is an origin too. ``origin`` in each returned leg is
    the System the jump started from.
    """
    n = len(nodes)
    if si == ei:
        return (0.0, 0.0, 0.0, 0.0, (), ()) if return_label else []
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
    insert = insert_label_strict if wait_first else insert_label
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
                        insert(bucket, (wait + cd, ly + dl, nf, nc,
                                              pnames + (key,),
                                              legs + ((osys, v),)))
        labels = new_labels
    final = labels.get(ei)
    if not final:
        return None
    # Ranking among min-jump routes: Total LY as displayed (2 decimals),
    # then waiting (whole minutes, default-reduction model), then the
    # alphabetical order of the systems visited.
    best = min(final, key=lambda l: rank_key(l, wait_first))
    if return_label:
        return best
    return list(best[5])


def rank_key(l, wait_first):
    if wait_first:
        return (math.ceil(l[0] - EPS), round(l[1], 2), l[4])
    return (round(l[1], 2), math.ceil(l[0] - EPS), l[4])


def load_stargates(sde, systems):
    """Return systemID -> list of (dest systemID, x, y, z) for its stargates."""
    by_name = {s.name: s.id for s in systems.values()}
    out = {}
    with open_csv(sde, "mapDenormalize") as fh:
        header = next(fh).rstrip("\r\n").split(",")
        gi = header.index("groupID")
        si = header.index("solarSystemID")
        xi, yi, zi = (header.index(c) for c in ("x", "y", "z"))
        ni = header.index("itemName")
        for line in fh:
            parts = line.split(",", gi + 1)
            if len(parts) <= gi or parts[gi] != "10":
                continue
            row = next(csv.reader([line]))
            try:
                sid = int(row[si])
                name = row[ni]
                x, y, z = float(row[xi]), float(row[yi]), float(row[zi])
            except (ValueError, IndexError):
                continue
            if name.startswith("Stargate (") and name.endswith(")"):
                dest = by_name.get(name[len("Stargate ("):-1])
                if dest is not None:
                    out.setdefault(sid, []).append((dest, x, y, z))
    return out


def load_station_positions(sde):
    pos = {}
    with open_csv(sde, "staStations") as fh:
        for row in csv.DictReader(fh):
            try:
                pos[row["stationName"]] = (float(row["x"]), float(row["y"]),
                                           float(row["z"]))
            except (ValueError, KeyError):
                continue
    return pos


def hs_entrances(sde, systems, stations, gates, end_sys, max_extra):
    """Candidate entrances into high-sec for a high-sec destination.

    Returns a sorted list of (station->gate distance, high-sec gates,
    station name, entrance systemID, path of systemIDs from the entrance to
    the destination).
    """
    hs = {sid for sid, s in systems.items() if s.is_highsec and s.is_kspace}
    # BFS over high-sec only from the destination.
    dist = {end_sys.id: 0}
    q = deque([end_sys.id])
    while q:
        v = q.popleft()
        for u in gates.get(v, ()):
            if u in hs and u not in dist:
                dist[u] = dist[v] + 1
                q.append(u)
    st_by_sys = {}
    for name, (_, sid) in stations.items():
        st_by_sys.setdefault(sid, []).append(name)
    # (entrance, hs neighbour, gate count)
    links = []
    for h, dh in dist.items():
        for e in gates.get(h, ()):
            s = systems.get(e)
            if s is None or not s.can_jump_into or e not in st_by_sys:
                continue
            links.append((e, h, dh + 1))
    if not links:
        die("no high security entrance found")
    limit = min(g for _, _, g in links) + max_extra
    links = [l for l in links if l[2] <= limit]
    sg = load_stargates(sde, systems)
    spos = load_station_positions(sde)

    # Among the shortest high-sec gate paths prefer the safest one: highest
    # total security, then the alphabetical sequence of system names.
    best_path = {end_sys.id: (-systems[end_sys.id].security,
                              (systems[end_sys.id].name,),
                              [end_sys.id])}

    def hs_path(h):
        if h in best_path:
            return best_path[h][2]
        stack = [h]
        while stack:
            v = stack[-1]
            nxt = [u for u in gates.get(v, ())
                   if dist.get(u) == dist[v] - 1]
            todo = [u for u in nxt if u not in best_path]
            if todo:
                stack.extend(todo)
                continue
            stack.pop()
            if v in best_path:
                continue
            sv = systems[v]
            best_path[v] = min(
                (best_path[u][0] - sv.security, (sv.name,) + best_path[u][1],
                 [v] + best_path[u][2]) for u in nxt)
        return best_path[h][2]

    cands = []
    for e, h, g in links:
        gpos = [(x, y, z) for d, x, y, z in sg.get(e, ()) if d == h]
        if not gpos:
            continue
        gx, gy, gz = gpos[0]
        best = None
        for name in st_by_sys[e]:
            p = spos.get(name)
            if p is None:
                continue
            d = math.sqrt((p[0] - gx) ** 2 + (p[1] - gy) ** 2
                          + (p[2] - gz) ** 2)
            if best is None or (d, name) < best:
                best = (d, name)
        if best is None:
            continue
        cands.append((best[0], g, best[1], e, [e] + hs_path(h)))
    cands.sort(key=lambda c: (c[0], c[1], c[2], c[3]))
    return cands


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
    p.add_argument("--max-extra-gates", "-gates", type=int, default=0,
                   dest="max_extra_gates",
                   help="extra high-sec gates allowed for a closer station")
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "plan":
        argv = argv[1:]
    args = p.parse_args(argv)
    if args.max_extra_gates < 0:
        die("--max-extra-gates must be a non-negative integer")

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
    hs_end = end_sys.is_highsec and end_sys.is_kspace
    if not end_sys.can_jump_into and not hs_end:
        die("end station must not be in pochven, zarzakh, or wormhole space")

    # Docking station per system for midpoints: alphabetically first name.
    sys_station = {}
    for name, (stid, sid) in stations.items():
        cur = sys_station.get(sid)
        if cur is None or name < cur[1]:
            sys_station[sid] = (stid, name)

    node_ids = {sid for sid in sys_station
                if sid in systems and systems[sid].can_jump_into}
    node_ids.add(start_sys.id)
    if not hs_end:
        node_ids.add(end_sys.id)
    nodes = sorted((systems[s] for s in node_ids), key=lambda s: s.id)
    idx_of = {s.id: i for i, s in enumerate(nodes)}
    coords = np.array([[s.x, s.y, s.z] for s in nodes], dtype=np.float64)

    gates = None
    origins = None
    if args.cloak:
        gates = load_gates(args.sde)
        origins = []
        for i, s in enumerate(nodes):
            origins.append((i, s))
            for g in sorted(gates.get(s.id, ())):
                if g in systems:
                    origins.append((i, systems[g]))

    si = idx_of[start_sys.id]
    gate_path = None  # systems walked through from the entrance to the end
    final_dock = args.end
    if not hs_end:
        route = plan(si, idx_of[end_sys.id], nodes, coords, args.range,
                     ROUTING_REDUCTION, origins)
    else:
        if gates is None:
            gates = load_gates(args.sde)
        cands = hs_entrances(args.sde, systems, stations, gates, end_sys,
                             args.max_extra_gates)
        route = None
        # Every entrance within the allowed high-sec gate budget is a
        # candidate. The jump legs to an entrance use the same ranking as
        # for low-sec destinations; across entrances the route with the
        # fewest jumps wins, then Total LY, then waiting, then the warp
        # distance from the docking station to the entrance gate, then the
        # number of high-sec gates, then the alphabetical order.
        labels = {}
        best = None
        for dist, ngates, st_name, ent_id, path in cands:
            if ent_id not in labels:
                labels[ent_id] = plan(si, idx_of[ent_id], nodes, coords,
                                      args.range, ROUTING_REDUCTION, origins,
                                      return_label=True)
            lab = labels[ent_id]
            if lab is None:
                continue
            names = tuple(nm for nm, _ in lab[4]) + tuple(
                systems[s].name for s in path)
            key = (len(lab[5]), round(lab[1], 2), math.ceil(lab[0] - EPS),
                   dist, ngates, names)
            if best is None or key < best[0]:
                best = (key, list(lab[5]), st_name, path)
        if best is not None:
            _, route, final_dock, gate_path = best
        if route is not None:
            ent_sid = gate_path[0]
            if ent_sid in sys_station:
                sys_station[ent_sid] = (stations[final_dock][0], final_dock)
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
        dock = final_dock if k == len(route) else sys_station[b.id][1]
        out.append("UNDOCK")
        if osys.id != prev.id:
            out.append(f"GO: {prev.name} ({format_security(prev.security)})"
                       f" -> {osys.name} ({format_security(osys.security)})")
        prev = b
        out.append(f"JUMP {d:.2f} LY: {b.name} ({ceil_k(iso):,}K isotopes)")
        out.append(f"DOCK: {dock}")
    if gate_path is not None:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{systems[g].name} ({format_security(systems[g].security)})"
            for g in gate_path))
        out.append(f"DOCK: {args.end}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_time(cooldown)}")
    out.append(f"  End Fatigue: {fmt_time(fatigue)}")
    out.append(f"  Isotopes Used: {ceil_k(total_iso):,}K")
    out.append(f"  Time Waiting: {fmt_time(waiting)}")
    out.append(f"  Total LY: {total_ly:.2f}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
