#!/usr/bin/env python3
"""Jump Freighter logistics route planner."""
import argparse
import bz2
import csv
import math
import os
import sys
from collections import deque
from decimal import ROUND_HALF_UP, Decimal

LY_METERS = 9_460_730_472_580_800.0
POCHVEN_REGION_ID = 10000070
ZARZAKH_SYSTEM_ID = 30100000
ZARZAKH_REGION_ID = 10001000
MAX_FATIGUE = 300.0  # minutes
MAX_COOLDOWN = 30.0  # minutes
EPS = 1e-9


class PlannerError(Exception):
    pass


def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", encoding="utf-8", newline="")
    plain = os.path.join(sde_dir, name)
    if os.path.exists(plain):
        return open(plain, "r", encoding="utf-8", newline="")
    raise PlannerError(f"SDE file not found: {path}")


def load_sde(sde_dir):
    systems = {}
    with _open_csv(sde_dir, "mapSolarSystems.csv") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
                sec = float(row["security"])
                pos = (float(row["x"]) / LY_METERS,
                       float(row["y"]) / LY_METERS,
                       float(row["z"]) / LY_METERS)
                region = int(row["regionID"])
            except (ValueError, KeyError):
                continue
            systems[sid] = {
                "id": sid,
                "name": row["solarSystemName"],
                "security": sec,
                "region": region,
                "pos": pos,
                "stations": [],
            }
    stations = {}
    with _open_csv(sde_dir, "staStations.csv") as fh:
        for row in csv.DictReader(fh):
            try:
                sid = int(row["solarSystemID"])
            except (ValueError, KeyError):
                continue
            name = row["stationName"]
            stations[name] = sid
            if sid in systems:
                systems[sid]["stations"].append(name)
    for s in systems.values():
        s["stations"].sort()
    return systems, stations


def rounded_security(sec):
    return float(Decimal(repr(sec)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def is_valid_destination(system):
    if system["id"] == ZARZAKH_SYSTEM_ID or system["region"] == ZARZAKH_REGION_ID:
        return False
    if system["region"] == POCHVEN_REGION_ID:
        return False
    if rounded_security(system["security"]) >= 0.5:
        return False
    return True


def distance(a, b):
    pa, pb = a["pos"], b["pos"]
    return math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + (pa[2] - pb[2]) ** 2)


def simulate(dists, reduction):
    """Return (fatigue, cooldown, waiting) after performing the jumps."""
    factor = 1.0 - reduction / 100.0
    fatigue = 0.0
    cooldown = 0.0
    waiting = 0.0
    for d in dists:
        if cooldown > 0:
            waiting += cooldown
            fatigue = max(0.0, fatigue - cooldown)
            cooldown = 0.0
        eff = factor * d
        if fatigue <= 0 and cooldown <= 0:
            fatigue = 10.0 * (1.0 + eff)
            cooldown = 1.0 + eff
        else:
            # New values are computed from the *pre-jump* fatigue.
            base = max(fatigue, 10.0)
            fatigue = base * (1.0 + eff)
            cooldown = base / 10.0
        fatigue = min(max(fatigue, 0.0), MAX_FATIGUE)
        cooldown = min(max(cooldown, 0.0), MAX_COOLDOWN)
    return fatigue, cooldown, waiting


def ceil_minutes(value):
    return int(math.ceil(value - EPS)) if value > EPS else 0


def fmt_hhmm(minutes):
    m = ceil_minutes(minutes)
    return f"{m // 60:02d}:{m % 60:02d}"


def isotopes(d, fuel):
    raw = d * fuel
    return int(math.ceil(raw / 1000.0 - EPS)) if raw > EPS else 0


def plan(systems, start_sys, end_sys, max_range, reduction):
    if start_sys["id"] == end_sys["id"]:
        return [start_sys]
    candidates = [s for s in systems.values()
                  if s["stations"] and is_valid_destination(s)]
    # Spatial grid for neighbour lookup.
    cell = float(max_range)
    grid = {}

    def key(pos):
        return (int(math.floor(pos[0] / cell)),
                int(math.floor(pos[1] / cell)),
                int(math.floor(pos[2] / cell)))

    for s in candidates:
        grid.setdefault(key(s["pos"]), []).append(s)

    neigh_cache = {}

    def neighbours(s):
        if s["id"] in neigh_cache:
            return neigh_cache[s["id"]]
        kx, ky, kz = key(s["pos"])
        out = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for t in grid.get((kx + dx, ky + dy, kz + dz), ()):
                        if t["id"] != s["id"] and distance(s, t) <= max_range:
                            out.append(t)
        neigh_cache[s["id"]] = out
        return out

    def bfs(src):
        dist = {src["id"]: 0}
        q = deque([src])
        while q:
            cur = q.popleft()
            for n in neighbours(cur):
                if n["id"] not in dist:
                    dist[n["id"]] = dist[cur["id"]] + 1
                    q.append(n)
        return dist

    from_start = bfs(start_sys)
    if end_sys["id"] not in from_start:
        raise PlannerError("No route found within jump range")
    k = from_start[end_sys["id"]]
    # Distances to end (graph is symmetric among candidates; start may be
    # outside candidates but only appears as source).
    to_end = bfs(end_sys)

    best = None
    path = [start_sys]

    def dfs(cur, depth):
        nonlocal best
        if depth == k:
            if cur["id"] == end_sys["id"]:
                dists = [distance(path[i], path[i + 1]) for i in range(len(path) - 1)]
                _, _, waiting = simulate(dists, reduction)
                total = sum(dists)
                score = (ceil_minutes(waiting), round(total, 9),
                         tuple(s["name"] for s in path[1:]))
                if best is None or score < best[0]:
                    best = (score, list(path))
            return
        for n in neighbours(cur):
            if from_start.get(n["id"]) == depth + 1 and to_end.get(n["id"]) == k - depth - 1:
                path.append(n)
                dfs(n, depth + 1)
                path.pop()

    dfs(start_sys, 0)
    return best[1]


def int_in_range(lo, hi):
    def parse(value):
        try:
            iv = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid int value: {value!r}")
        if iv < lo or iv > hi:
            raise argparse.ArgumentTypeError(f"must be in [{lo},{hi}]")
        return iv
    return parse


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan Jump Freighter routes.")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--range", type=int_in_range(5, 10), default=10)
    p.add_argument("--fuel", type=int_in_range(1, 10000), default=10000)
    p.add_argument("--reduction", type=int_in_range(0, 100), default=90)
    args = p.parse_args(argv)

    try:
        systems, stations = load_sde(args.sde)
        if args.start not in stations or stations[args.start] not in systems:
            raise PlannerError(f"Start is not a valid station: {args.start}")
        if args.end not in stations or stations[args.end] not in systems:
            raise PlannerError(f"End is not a valid station: {args.end}")
        start_sys = systems[stations[args.start]]
        end_sys = systems[stations[args.end]]
        if not is_valid_destination(end_sys):
            raise PlannerError(f"End station is in an invalid system: {end_sys['name']}")
        route = plan(systems, start_sys, end_sys, args.range, args.reduction)
    except PlannerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    dists = [distance(route[i], route[i + 1]) for i in range(len(route) - 1)]
    fatigue, cooldown, waiting = simulate(dists, args.reduction)
    out = [f"START: {args.start}"]
    total_iso = 0
    for i, d in enumerate(dists):
        target = route[i + 1]
        iso = isotopes(d, args.fuel)
        total_iso += iso
        out.append("UNDOCK")
        out.append(f"JUMP {d:.2f} LY: {target['name']} ({iso}K isotopes)")
        dock = args.end if i == len(dists) - 1 else target["stations"][0]
        out.append(f"DOCK: {dock}")
    out.append("SUMMARY:")
    out.append(f"  End Cooldown: {fmt_hhmm(cooldown)}")
    out.append(f"  End Fatigue: {fmt_hhmm(fatigue)}")
    out.append(f"  Isotopes Used: {total_iso:,}K")
    out.append(f"  Time Waiting: {fmt_hhmm(waiting)}")
    out.append(f"  Total LY: {sum(dists):.2f}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
