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


station_pos = {}  # station name -> (x, y, z) in meters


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
            try:
                station_pos[name] = (float(row["x"]), float(row["y"]), float(row["z"]))
            except (ValueError, KeyError):
                pass
            if sid in systems:
                systems[sid]["stations"].append(name)
    for s in systems.values():
        s["stations"].sort()
    return systems, stations


def rounded_security(sec):
    return float(Decimal(repr(sec)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def is_special(system):
    return (system["id"] == ZARZAKH_SYSTEM_ID or system["region"] == ZARZAKH_REGION_ID
            or system["region"] == POCHVEN_REGION_ID)


def is_high_sec(system):
    return rounded_security(system["security"]) >= 0.5


def is_valid_destination(system):
    if is_special(system):
        return False
    if is_high_sec(system):
        return False
    return True


def load_stargates(sde_dir):
    """Return {(system_id, destination_system_name): (x, y, z)}."""
    out = {}
    with _open_csv(sde_dir, "mapDenormalize.csv") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        idx = {name: i for i, name in enumerate(header)}
        gi, si, ni = idx["groupID"], idx["solarSystemID"], idx["itemName"]
        xi, yi, zi = idx["x"], idx["y"], idx["z"]
        for row in reader:
            if row[gi] != "10":
                continue
            name = row[ni]
            m = name.find("(")
            if not name.startswith("Stargate") or m < 0 or not name.endswith(")"):
                continue
            try:
                key = (int(row[si]), name[m + 1:-1])
                out[key] = (float(row[xi]), float(row[yi]), float(row[zi]))
            except ValueError:
                continue
    return out


def hs_entries(systems, gates, stargates, end_sys):
    """Return entry candidates for a high-sec destination.

    Each candidate holds the non-HS entry system, its station closest to the
    stargate leading into HS, that distance, and the gate path to the end.
    """
    dist = {end_sys["id"]: 0}
    q = deque([end_sys["id"]])
    while q:
        cur = q.popleft()
        for nb in gates.get(cur, ()):
            if nb not in dist and is_high_sec(systems[nb]) and not is_special(systems[nb]):
                dist[nb] = dist[cur] + 1
                q.append(nb)

    def path_from(hid):
        path = [hid]
        cur = hid
        while dist[cur] > 0:
            cur = min((nb for nb in gates.get(cur, ()) if dist.get(nb) == dist[cur] - 1),
                      key=lambda sid: systems[sid]["name"])
            path.append(cur)
        return path

    entries = set()
    for hid in dist:
        for nb in gates.get(hid, ()):
            e = systems[nb]
            if e["stations"] and is_valid_destination(e):
                entries.add(nb)
    result = []
    for eid in entries:
        e = systems[eid]
        for hid in gates.get(eid, ()):
            if hid not in dist:
                continue
            gpos = stargates.get((eid, systems[hid]["name"]))
            best = None
            for st in e["stations"]:
                sp = station_pos.get(st)
                d = float("inf") if gpos is None or sp is None else math.dist(sp, gpos)
                if best is None or (d, st) < best:
                    best = (d, st)
            path = [eid] + path_from(hid)
            result.append({
                "entry": e,
                "station": best[1],
                "gate_dist": best[0],
                "gates": len(path) - 1,
                "path": [systems[sid] for sid in path],
            })
    return result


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


def load_gates(sde_dir, systems):
    gates = {}
    with _open_csv(sde_dir, "mapSolarSystemJumps.csv") as fh:
        for row in csv.DictReader(fh):
            try:
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
            except (ValueError, KeyError):
                continue
            if a in systems and b in systems and a != b:
                gates.setdefault(a, set()).add(b)
                gates.setdefault(b, set()).add(a)
    return {k: sorted(v, key=lambda sid: systems[sid]["name"]) for k, v in gates.items()}


def plan(systems, start_sys, end_sys, max_range, reduction, gates=None):
    """Return list of legs (gate_system_or_None, target_system, distance).

    With ``gates`` (cloak mode), each leg may first take one stargate from the
    current system to an adjacent system and jump from there.
    """
    if start_sys["id"] == end_sys["id"]:
        return []
    candidates = [s for s in systems.values()
                  if s["stations"] and is_valid_destination(s)]
    cell = float(max_range)
    grid = {}

    def key(pos):
        return (int(math.floor(pos[0] / cell)),
                int(math.floor(pos[1] / cell)),
                int(math.floor(pos[2] / cell)))

    for s in candidates:
        grid.setdefault(key(s["pos"]), []).append(s)

    def in_range_of(origin):
        kx, ky, kz = key(origin["pos"])
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for t in grid.get((kx + dx, ky + dy, kz + dz), ()):
                        if t["id"] != origin["id"]:
                            d = distance(origin, t)
                            if d <= max_range:
                                yield t, d

    edge_cache = {}

    def edges(s):
        """Map target id -> (distance, gate_system_or_None, target)."""
        if s["id"] in edge_cache:
            return edge_cache[s["id"]]
        out = {}
        for t, d in in_range_of(s):
            out[t["id"]] = (d, None, t)
        if gates is not None:
            for gid in gates.get(s["id"], ()):
                g = systems[gid]
                for t, d in in_range_of(g):
                    if t["id"] == s["id"]:
                        continue
                    cur = out.get(t["id"])
                    if cur is None or d < cur[0] - EPS:
                        out[t["id"]] = (d, g, t)
        edge_cache[s["id"]] = out
        return out

    # Forward layered BFS from start, stopping at the level containing end.
    from_start = {start_sys["id"]: 0}
    layer = [start_sys]
    k = None
    depth = 0
    while layer and k is None:
        nxt = []
        for cur in layer:
            for tid, (_, _, t) in edges(cur).items():
                if tid not in from_start:
                    from_start[tid] = depth + 1
                    nxt.append(t)
        depth += 1
        if end_sys["id"] in from_start:
            k = depth
        layer = nxt
    if k is None:
        raise PlannerError("No route found within jump range")

    # Backward pruning: keep nodes that can reach end along layered edges.
    useful = {end_sys["id"]}
    by_level = {}
    for sid, lvl in from_start.items():
        by_level.setdefault(lvl, []).append(sid)
    for lvl in range(k - 1, -1, -1):
        for sid in by_level.get(lvl, ()):
            e = edges(systems[sid])
            if any(tid in useful and from_start.get(tid) == lvl + 1 for tid in e):
                useful.add(sid)

    best = None
    legs = []

    def dfs(cur, depth):
        nonlocal best
        if depth == k:
            if cur["id"] == end_sys["id"]:
                dists = [leg[2] for leg in legs]
                _, _, waiting = simulate(dists, reduction)
                total = sum(dists)
                score = (ceil_minutes(waiting), round(total, 9),
                         tuple(leg[1]["name"] for leg in legs),
                         tuple(leg[0]["name"] if leg[0] else "" for leg in legs))
                if best is None or score < best[0]:
                    best = (score, list(legs))
            return
        for tid, (d, g, t) in edges(cur).items():
            if from_start.get(tid) == depth + 1 and tid in useful:
                if depth + 1 == k and tid != end_sys["id"]:
                    continue
                legs.append((g, t, d))
                dfs(t, depth + 1)
                legs.pop()

    dfs(start_sys, 0)
    return best[1]


def plan_high_sec(systems, all_gates, start_sys, end_sys, args, gates):
    """Pick the HS entry and the jump route to it; return (route, choice)."""
    stargates = load_stargates(args.sde)
    cands = hs_entries(systems, all_gates, stargates, end_sys)
    if not cands:
        raise PlannerError("No high-sec entry system found for destination")
    min_gates = min(c["gates"] for c in cands)
    cands = [c for c in cands if c["gates"] <= min_gates + args.max_extra_gates]
    cands.sort(key=lambda c: (c["gate_dist"], c["gates"]))
    route_cache = {}

    def route_to(entry):
        if entry["id"] not in route_cache:
            try:
                route_cache[entry["id"]] = plan(systems, start_sys, entry, args.range,
                                                args.reduction, gates)
            except PlannerError:
                route_cache[entry["id"]] = None
        return route_cache[entry["id"]]

    i = 0
    while i < len(cands):
        # Candidates tied on gate distance are compared on the remaining criteria.
        j = i
        while j < len(cands) and abs(cands[j]["gate_dist"] - cands[i]["gate_dist"]) <= 1e-6:
            j += 1
        best = None
        for c in cands[i:j]:
            r = route_to(c["entry"])
            if r is None:
                continue
            dists = [leg[2] for leg in r]
            _, _, waiting = simulate(dists, args.reduction)
            score = (c["gates"], len(r), ceil_minutes(waiting), round(sum(dists), 9),
                     tuple(leg[1]["name"] for leg in r),
                     tuple(s["name"] for s in c["path"]), c["station"])
            if best is None or score < best[0]:
                best = (score, r, c)
        if best is not None:
            return best[1], best[2]
        i = j
    raise PlannerError("No route found within jump range")


def fmt_sec(sec):
    r = rounded_security(sec)
    if r == 0:
        r = 0.0
    return f"{r:.1f}"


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
    p.add_argument("--cloak", action="store_true",
                   help="Allow one gate before each jump (jump from cloak).")
    p.add_argument("--max-extra-gates", "-gates", dest="max_extra_gates",
                   type=int_in_range(0, 10 ** 9), default=0,
                   help="Extra high-sec gates allowed for a closer entry station.")
    args = p.parse_args(argv)

    try:
        systems, stations = load_sde(args.sde)
        if args.start not in stations or stations[args.start] not in systems:
            raise PlannerError(f"Start is not a valid station: {args.start}")
        if args.end not in stations or stations[args.end] not in systems:
            raise PlannerError(f"End is not a valid station: {args.end}")
        start_sys = systems[stations[args.start]]
        end_sys = systems[stations[args.end]]
        if is_special(end_sys):
            raise PlannerError(f"End station is in an invalid system: {end_sys['name']}")
        hs_choice = None
        all_gates = None
        if is_high_sec(end_sys) or args.cloak:
            all_gates = load_gates(args.sde, systems)
        gates = all_gates if args.cloak else None
        if is_high_sec(end_sys):
            route, hs_choice = plan_high_sec(systems, all_gates, start_sys, end_sys,
                                             args, gates)
        else:
            route = plan(systems, start_sys, end_sys, args.range, args.reduction, gates)
    except PlannerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    dists = [leg[2] for leg in route]
    fatigue, cooldown, waiting = simulate(dists, args.reduction)
    out = [f"START: {args.start}"]
    total_iso = 0
    origin = start_sys
    for i, (gate, target, d) in enumerate(route):
        iso = isotopes(d, args.fuel)
        total_iso += iso
        out.append("UNDOCK")
        if gate is not None:
            out.append(f"GO: {origin['name']} ({fmt_sec(origin['security'])}) -> "
                       f"{gate['name']} ({fmt_sec(gate['security'])})")
        out.append(f"JUMP {d:.2f} LY: {target['name']} ({iso}K isotopes)")
        if i == len(route) - 1:
            dock = hs_choice["station"] if hs_choice else args.end
        else:
            dock = target["stations"][0]
        out.append(f"DOCK: {dock}")
        origin = target
    if hs_choice:
        out.append("UNDOCK")
        out.append("GO: " + " -> ".join(
            f"{s['name']} ({fmt_sec(s['security'])})" for s in hs_choice["path"]))
        out.append(f"DOCK: {args.end}")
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
