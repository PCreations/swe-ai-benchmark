#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH_LOCK_SECONDS = 6 * 3600.0


def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".csv.bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", encoding="utf-8", newline="")
    return open(os.path.join(sde_dir, name + ".csv"), "r", encoding="utf-8", newline="")


class Universe:
    def __init__(self, sde_dir):
        self.systems = {}
        self.system_by_name = {}
        self.system_by_lower = {}
        self.adj = {}
        self.gates = {}
        self.stations = {}
        self.station_by_name = {}
        self.station_by_lower = {}
        self._load(sde_dir)

    def _load(self, sde_dir):
        with _open_csv(sde_dir, "mapSolarSystems") as f:
            for row in csv.DictReader(f):
                sid = int(row["solarSystemID"])
                name = row["solarSystemName"]
                self.systems[sid] = {"name": name, "security": float(row["security"])}
                self.system_by_name[name] = sid
                self.system_by_lower.setdefault(name.lower(), sid)
                self.adj.setdefault(sid, set())
        with _open_csv(sde_dir, "mapSolarSystemJumps") as f:
            for row in csv.DictReader(f):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a in self.systems and b in self.systems and a != b:
                    self.adj[a].add(b)
                    self.adj[b].add(a)
        with _open_csv(sde_dir, "mapDenormalize") as f:
            for row in csv.DictReader(f):
                if row["groupID"] != "10":
                    continue
                name = row["itemName"]
                if not (name.startswith("Stargate (") and name.endswith(")")):
                    continue
                dest = self.system_by_name.get(name[len("Stargate ("):-1])
                try:
                    src = int(row["solarSystemID"])
                except ValueError:
                    continue
                if dest is None:
                    continue
                self.gates[(src, dest)] = (float(row["x"]), float(row["y"]), float(row["z"]))
        with _open_csv(sde_dir, "staStations") as f:
            for row in csv.DictReader(f):
                stid = int(row["stationID"])
                name = row["stationName"]
                self.stations[stid] = {
                    "name": name,
                    "system": int(row["solarSystemID"]),
                    "pos": (float(row["x"]), float(row["y"]), float(row["z"])),
                }
                self.station_by_name[name] = stid
                self.station_by_lower.setdefault(name.lower(), stid)

    def gate_pos(self, src, dest):
        return self.gates.get((src, dest), (0.0, 0.0, 0.0))

    def resolve(self, name):
        if name in self.station_by_name:
            return ("station", self.station_by_name[name])
        if name in self.system_by_name:
            return ("system", self.system_by_name[name])
        low = name.strip().lower()
        if low in self.station_by_lower:
            return ("station", self.station_by_lower[low])
        if low in self.system_by_lower:
            return ("system", self.system_by_lower[low])
        return None


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def warp_time(distance_m, warp_speed_au, top_speed):
    if distance_m <= 0:
        return 0.0
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1e-9  # stationary ship: avoid log(inf)
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if distance_m < d_min:
        v_warp = distance_m * k_a * k_d / (k_a + k_d)
    else:
        cruise = (distance_m - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a if v_warp > k_a else 0.0
    t_decel = math.log(v_warp / v_drop) / k_d if v_warp > v_drop else 0.0
    return t_accel + cruise + t_decel


def format_security(sec):
    r = math.floor(sec * 10 + 0.5) / 10.0
    if r == 0:
        r = 0.0
    return "%.1f" % r


def format_time(seconds):
    minutes = int(math.ceil(seconds / 60.0 - 1e-9)) if seconds > 0 else 0
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def plan(u, start, end, args):
    """Return (systems_path, total_seconds) or None if unreachable."""
    align = float(math.ceil(args.align))
    gate_t = args.gate_time
    dock_t = args.dock_time

    def travel(a, b):
        return align + warp_time(dist(a, b), args.warp_speed, args.top_speed)

    zarzakh = u.system_by_name.get("Zarzakh")
    s_kind, s_id = start
    e_kind, e_id = end

    # Nodes:
    #   ('station', id)                        docked at station
    #   ('gate', sys, dest, locked)            in space at gate in sys leading to dest;
    #                                          locked => entered Zarzakh through this gate
    #   ('space', sys)                         in space, system without gates
    if s_kind == "station":
        start_node = ("station", s_id)
        start_sys = u.stations[s_id]["system"]
    else:
        start_sys = s_id
        neigh = sorted(u.adj.get(s_id, ()), key=lambda x: u.systems[x]["name"])
        start_node = ("gate", s_id, neigh[0], False) if neigh else ("space", s_id)

    if e_kind == "system" and start_sys == e_id:
        return [start_sys], 0.0
    if e_kind == "station" and s_kind == "station" and s_id == e_id:
        return [start_sys], 0.0

    def pos_of(node):
        if node[0] == "station":
            return u.stations[node[1]]["pos"]
        if node[0] == "gate":
            return u.gate_pos(node[1], node[2])
        return (0.0, 0.0, 0.0)

    def sys_of(node):
        if node[0] == "station":
            return u.stations[node[1]]["system"]
        return node[1]

    GOAL = ("goal",)
    best = {start_node: 0.0}
    prev = {start_node: None}
    heap = [(0.0, 0, start_node)]
    counter = 1

    def relax(nxt, nt, frm):
        nonlocal counter
        if nt < best.get(nxt, math.inf) - 1e-9:
            best[nxt] = nt
            prev[nxt] = frm
            heapq.heappush(heap, (nt, counter, nxt))
            counter += 1

    while heap:
        t, _, node = heapq.heappop(heap)
        if t > best.get(node, math.inf):
            continue
        if node == GOAL:
            break
        if node[0] == "arrive":
            relax(GOAL, t, node)
            continue
        cur_sys = sys_of(node)
        here = pos_of(node)
        undock = dock_t if node[0] == "station" else 0.0
        if e_kind == "station" and u.stations[e_id]["system"] == cur_sys and node != ("station", e_id):
            relax(GOAL, t + undock + travel(here, u.stations[e_id]["pos"]) + dock_t, node)
        for nb in u.adj.get(cur_sys, ()):
            if node[0] == "gate" and node[2] == nb:
                move = 0.0  # already sitting on that gate
            else:
                move = undock + travel(here, u.gate_pos(cur_sys, nb))
            if cur_sys == zarzakh and node[0] == "gate" and node[3] and node[2] != nb:
                # Gate lock: cannot leave through another gate until 6h after entry.
                move = max(move, ZARZAKH_LOCK_SECONDS)
            nt = t + move + gate_t
            if e_kind == "system" and nb == e_id:
                relax(("arrive", nb, cur_sys), nt, node)
            else:
                relax(("gate", nb, cur_sys, nb == zarzakh), nt, node)
        # Docking at an intermediate station in Zarzakh never helps (lock is kept and
        # the route only gets longer), so intermediate stations are not expanded.

    if GOAL not in best:
        return None
    path = []
    n = GOAL
    while n is not None:
        path.append(n)
        n = prev.get(n)
    path.reverse()
    systems = []
    for n in path:
        if n == GOAL:
            continue
        s = n[1] if n[0] == "arrive" else sys_of(n)
        if not systems or systems[-1] != s:
            systems.append(s)
    return systems, best[GOAL]


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan a route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=float, required=True)
    p.add_argument("--top-speed", type=float, required=True)
    p.add_argument("--warp-speed", type=float, required=True)
    p.add_argument("--dock-time", type=float, required=True)
    p.add_argument("--gate-time", type=float, required=True)
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    checks = (("--align", args.align, True), ("--top-speed", args.top_speed, False),
              ("--warp-speed", args.warp_speed, True), ("--dock-time", args.dock_time, True),
              ("--gate-time", args.gate_time, True))
    for name, val, strict in checks:
        if math.isnan(val) or math.isinf(val) or (val <= 0 if strict else val < 0):
            p.error("%s must be %s 0" % (name, ">" if strict else ">="))

    u = Universe(args.sde)
    start = u.resolve(args.start)
    if start is None:
        print("ERROR: unknown start '%s'" % args.start, file=sys.stderr)
        return 1
    end = u.resolve(args.end)
    if end is None:
        print("ERROR: unknown end '%s'" % args.end, file=sys.stderr)
        return 1

    result = plan(u, start, end, args)
    if result is None:
        print("ERROR: no route found", file=sys.stderr)
        return 1
    systems, total = result

    out = []
    if start[0] == "station":
        out.append("START: %s" % u.stations[start[1]]["name"])
    else:
        out.append("START: %s" % u.systems[start[1]]["name"])
    moved = total > 0
    if start[0] == "station" and moved:
        out.append("UNDOCK")
    if len(systems) > 1:
        out.append("GO: " + " -> ".join(
            "%s (%s)" % (u.systems[s]["name"], format_security(u.systems[s]["security"]))
            for s in systems))
    if end[0] == "station" and moved:
        out.append("DOCK: %s" % u.stations[end[1]]["name"])
    out.append("DONE: %s" % format_time(total))
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
