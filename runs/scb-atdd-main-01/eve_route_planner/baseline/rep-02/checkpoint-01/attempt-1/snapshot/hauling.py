#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export."""
import argparse
import bz2
import csv
import heapq
import io
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH_LOCK = 6 * 3600.0
STARGATE_GROUP = "10"


def _open_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        return io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
    return open(path[:-4], encoding="utf-8", newline="")


class Universe:
    def __init__(self, sde):
        self.systems = {}          # id -> {name, security}
        self.system_by_name = {}
        self.stations = {}         # id -> {name, system, pos}
        self.station_by_name = {}
        self.gates = {}            # gate id -> {system, pos, dest_system, dest_gate}
        self.system_gates = {}     # system id -> [gate ids]
        self._load(sde)

    def _load(self, sde):
        with _open_csv(sde, "mapSolarSystems.csv.bz2") as f:
            for row in csv.DictReader(f):
                sid = int(row["solarSystemID"])
                self.systems[sid] = {"name": row["solarSystemName"],
                                     "security": float(row["security"])}
                self.system_by_name[row["solarSystemName"]] = sid
                self.system_gates[sid] = []
        with _open_csv(sde, "staStations.csv.bz2") as f:
            for row in csv.DictReader(f):
                stid = int(row["stationID"])
                self.stations[stid] = {
                    "name": row["stationName"],
                    "system": int(row["solarSystemID"]),
                    "pos": (float(row["x"]), float(row["y"]), float(row["z"])),
                }
                self.station_by_name[row["stationName"]] = stid
        adj = {}
        with _open_csv(sde, "mapSolarSystemJumps.csv.bz2") as f:
            for row in csv.DictReader(f):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                adj.setdefault(a, set()).add(b)
                adj.setdefault(b, set()).add(a)
        gates_in = {}  # system -> {dest system name: (gate id, pos)}
        with _open_csv(sde, "mapDenormalize.csv.bz2") as f:
            reader = csv.reader(f)
            header = next(reader)
            idx = {h: i for i, h in enumerate(header)}
            gi, si = idx["groupID"], idx["solarSystemID"]
            ii, ni = idx["itemID"], idx["itemName"]
            xi, yi, zi = idx["x"], idx["y"], idx["z"]
            for row in reader:
                if row[gi] != STARGATE_GROUP:
                    continue
                name = row[ni]
                dest = name
                if "(" in name and name.endswith(")"):
                    dest = name[name.index("(") + 1:-1]
                gates_in.setdefault(int(row[si]), {})[dest] = (
                    int(row[ii]), (float(row[xi]), float(row[yi]), float(row[zi])))
        for a, neigh in adj.items():
            if a not in self.systems:
                continue
            for b in neigh:
                if b not in self.systems:
                    continue
                g_ab = gates_in.get(a, {}).get(self.systems[b]["name"])
                g_ba = gates_in.get(b, {}).get(self.systems[a]["name"])
                if g_ab is None or g_ba is None:
                    continue
                if g_ab[0] not in self.gates:
                    self.gates[g_ab[0]] = {"system": a, "pos": g_ab[1],
                                           "dest_system": b, "dest_gate": g_ba[0]}
                    self.system_gates[a].append(g_ab[0])

    def resolve(self, name):
        if name in self.station_by_name:
            return ("station", self.station_by_name[name])
        if name in self.system_by_name:
            return ("system", self.system_by_name[name])
        low = name.lower()
        for n, i in self.station_by_name.items():
            if n.lower() == low:
                return ("station", i)
        for n, i in self.system_by_name.items():
            if n.lower() == low:
                return ("system", i)
        return None


def warp_time(distance, warp_speed_au, top_speed):
    """Time in seconds to warp `distance` meters (accel, cruise, decel)."""
    if distance <= 0:
        return 0.0
    ka = warp_speed_au
    kd = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0  # avoid log of zero for ships with no subwarp speed
    d_a = AU_IN_M
    d_d = v_warp / kd
    d_min = d_a + d_d
    cruise = 0.0
    if distance < d_min:
        v_warp = distance * ka * kd / (ka + kd)
    else:
        cruise = (distance - d_min) / v_warp
    t_acc = max(0.0, math.log(v_warp / ka) / ka)
    t_dec = max(0.0, math.log(v_warp / v_drop) / kd)
    return t_acc + cruise + t_dec


def dist(p, q):
    return math.sqrt((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2)


def format_security(sec):
    if 0.0 < sec < 0.05:
        return "0.1"
    r = math.floor(sec * 10 + 0.5) / 10.0
    return "%.1f" % (r + 0.0)


def plan(uni, start, end, args):
    """Return (total_seconds, [system ids along route]) or None."""
    align = float(math.ceil(args.align - 1e-9))
    dock = args.dock_time
    gate_t = args.gate_time
    zarzakh = uni.system_by_name.get("Zarzakh")

    def loc_system(loc):
        if loc[0] == "g":
            return uni.gates[loc[1]]["system"]
        return uni.stations[loc[1]]["system"]

    def loc_pos(loc):
        if loc[0] == "g":
            return uni.gates[loc[1]]["pos"]
        return uni.stations[loc[1]]["pos"]

    start_sys = start[1] if start[0] == "system" else uni.stations[start[1]]["system"]
    if start == end or (end[0] == "system" and end[1] == start_sys):
        return 0.0, [start_sys]

    # Locations: ("g", gate) in space at gate, ("s", st) in space at station,
    # ("d", st) docked in station.
    if start[0] == "station":
        start_loc = ("d", start[1])
    else:
        gates = uni.system_gates.get(start[1], [])
        if not gates:
            return None
        start_loc = ("g", min(gates, key=lambda g: uni.systems[
            uni.gates[g]["dest_system"]]["name"]))

    end_kind, end_id = end
    end_sys = end_id if end_kind == "system" else uni.stations[end_id]["system"]

    def is_goal(loc):
        if end_kind == "station":
            return loc == ("d", end_id)
        return loc_system(loc) == end_id

    # State: (loc, lock_gate, lock_expiry). Lock tracked only while in Zarzakh.
    start_state = (start_loc, None, None)
    best = {start_state: 0.0}
    prev = {start_state: None}
    counter = 0
    heap = [(0.0, counter, start_state)]
    goal_state = None
    while heap:
        t, _, state = heapq.heappop(heap)
        if best.get(state, math.inf) < t:
            continue
        loc, lock_gate, lock_exp = state
        if is_goal(loc):
            goal_state = state
            break
        sys_id = loc_system(loc)
        moves = []
        if loc[0] == "d":
            moves.append((t + dock, (("s", loc[1]), lock_gate, lock_exp)))
        else:
            here = loc_pos(loc)
            if loc[0] == "s":
                moves.append((t + dock, (("d", loc[1]), lock_gate, lock_exp)))
            for gid in uni.system_gates.get(sys_id, []):
                if ("g", gid) == loc:
                    continue
                cost = align + warp_time(dist(here, uni.gates[gid]["pos"]),
                                         args.warp_speed, args.top_speed)
                moves.append((t + cost, (("g", gid), lock_gate, lock_exp)))
            if end_kind == "station" and end_sys == sys_id and loc != ("s", end_id):
                cost = align + warp_time(dist(here, uni.stations[end_id]["pos"]),
                                         args.warp_speed, args.top_speed)
                moves.append((t + cost, (("s", end_id), lock_gate, lock_exp)))
            if loc[0] == "g":
                g = uni.gates[loc[1]]
                depart = t
                if sys_id == zarzakh and lock_gate is not None and lock_gate != loc[1]:
                    depart = max(t, lock_exp)  # wait out the lock
                arrive = depart + gate_t
                if g["dest_system"] == zarzakh:
                    ns = (("g", g["dest_gate"]), g["dest_gate"], arrive + ZARZAKH_LOCK)
                else:
                    ns = (("g", g["dest_gate"]), None, None)
                moves.append((arrive, ns))
        for nt, ns in moves:
            if nt < best.get(ns, math.inf):
                best[ns] = nt
                prev[ns] = state
                counter += 1
                heapq.heappush(heap, (nt, counter, ns))
    if goal_state is None:
        return None
    path = []
    s = goal_state
    while s is not None:
        path.append(s)
        s = prev[s]
    path.reverse()
    systems = []
    for st in path:
        sid = loc_system(st[0])
        if not systems or systems[-1] != sid:
            systems.append(sid)
    return best[goal_state], systems


def format_time(seconds):
    minutes = int(math.ceil(seconds / 60.0 - 1e-9))
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def _num(pred, msg):
    def conv(v):
        try:
            f = float(v)
        except ValueError:
            raise argparse.ArgumentTypeError("invalid number: %r" % v)
        if math.isnan(f) or math.isinf(f) or not pred(f):
            raise argparse.ArgumentTypeError(msg)
        return f
    return conv


def main(argv=None):
    p = argparse.ArgumentParser(description="EVE hauling route planner")
    p.add_argument("start")
    p.add_argument("end")
    pos = _num(lambda f: f > 0, "must be > 0")
    p.add_argument("--align", type=pos, required=True)
    p.add_argument("--top-speed", type=_num(lambda f: f >= 0, "must be >= 0"),
                   required=True)
    p.add_argument("--warp-speed", type=pos, required=True)
    p.add_argument("--dock-time", type=pos, required=True)
    p.add_argument("--gate-time", type=pos, required=True)
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    uni = Universe(args.sde)
    start = uni.resolve(args.start)
    if start is None:
        print("ERROR: unknown start '%s'" % args.start, file=sys.stderr)
        return 1
    end = uni.resolve(args.end)
    if end is None:
        print("ERROR: unknown end '%s'" % args.end, file=sys.stderr)
        return 1

    res = plan(uni, start, end, args)
    if res is None:
        print("ERROR: no route found", file=sys.stderr)
        return 1
    total, sys_ids = res

    def name_of(loc):
        if loc[0] == "station":
            return uni.stations[loc[1]]["name"]
        return uni.systems[loc[1]]["name"]

    moved = total > 0
    out = ["START: %s" % name_of(start)]
    if start[0] == "station" and moved:
        out.append("UNDOCK")
    if len(sys_ids) > 1:
        out.append("GO: " + " -> ".join(
            "%s (%s)" % (uni.systems[s]["name"],
                         format_security(uni.systems[s]["security"]))
            for s in sys_ids))
    if end[0] == "station" and moved:
        out.append("DOCK: %s" % name_of(end))
    out.append("DONE: %s" % format_time(total))
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
