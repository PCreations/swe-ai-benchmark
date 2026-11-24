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


def plan(si, ei, nodes, coords, rng, reduction=ROUTING_REDUCTION):
    """Return list of node indices (start..end) of the best route, or None."""
    n = len(nodes)
    if si == ei:
        return [si]
    cache = {}

    def dists_from(i):
        d = cache.get(i)
        if d is None:
            diff = coords - coords[i]
            d = np.sqrt((diff * diff).sum(axis=1))
            cache[i] = d
        return d

    jumpable = np.array([s.can_jump_into for s in nodes])
    in_range = lambda d: d <= rng  # noqa: E731

    # BFS backwards from the end over landable systems.
    dist_end = np.full(n, -1, dtype=np.int64)
    dist_end[ei] = 0
    q = deque([ei])
    while q and dist_end[si] < 0:
        u = q.popleft()
        d = dists_from(u)
        for v in np.nonzero(in_range(d) & (dist_end < 0))[0]:
            if v == si:
                dist_end[v] = dist_end[u] + 1
            elif jumpable[v]:
                dist_end[v] = dist_end[u] + 1
                q.append(v)
    if dist_end[si] < 0:
        return None

    factor = (100 - reduction) / 100.0
    # label: (wait, ly, fatigue, cooldown, path_names, path_idx)
    labels = {si: [(0.0, 0.0, 0.0, 0.0, (), (si,))]}
    for _ in range(int(dist_end[si])):
        new_labels = {}
        for u, lab_list in labels.items():
            d = dists_from(u)
            target = dist_end[u] - 1
            for v in np.nonzero(in_range(d) & (dist_end == target)
                                & jumpable)[0]:
                v = int(v)
                dl = float(d[v])
                eff = dl * factor
                vname = nodes[v].name
                bucket = new_labels.setdefault(v, [])
                for wait, ly, fat, cd, pnames, pidx in lab_list:
                    f0 = max(fat - cd, 0.0)
                    nf, nc = jump_step(f0, 0.0, eff)
                    insert_label(bucket, (wait + cd, ly + dl, nf, nc,
                                          pnames + (vname,), pidx + (v,)))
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

    route = plan(idx_of[start_sys.id], idx_of[end_sys.id], nodes, coords,
                 args.range, ROUTING_REDUCTION)
    if route is None:
        die("no route found")

    factor = (100 - args.reduction) / 100.0
    out = [f"START: {args.start}"]
    fatigue = cooldown = 0.0
    waiting = total_ly = total_iso = 0.0
    for k in range(1, len(route)):
        b = nodes[route[k]]
        diff = coords[route[k]] - coords[route[k - 1]]
        d = float(np.sqrt((diff * diff).sum()))
        if cooldown > 0:
            waiting += cooldown
            fatigue = max(fatigue - cooldown, 0.0)
            cooldown = 0.0
        fatigue, cooldown = jump_step(fatigue, cooldown, d * factor)
        iso = d * args.fuel
        total_iso += iso
        total_ly += d
        dock = args.end if k == len(route) - 1 else sys_station[b.id][1]
        out.append("UNDOCK")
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
