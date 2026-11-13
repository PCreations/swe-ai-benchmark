#!/usr/bin/env python3
"""Hauling route planner for New Eden using the EVE Static Data Export."""
import argparse
import bz2
import csv
import heapq
import io
import math
import os
import sys

AU_IN_M = 149_597_870_700
ZARZAKH_ID = 30100000
ZARZAKH_NAME = "Zarzakh"
ZARZAKH_LOCK = 6 * 3600.0
STARGATE_GROUP = "10"


# ---------------------------------------------------------------------------
# SDE loading
# ---------------------------------------------------------------------------

def _open(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        return io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
    plain = path[:-4] if path.endswith(".bz2") else path
    return open(plain, encoding="utf-8", newline="")


class Universe:
    def __init__(self, sde):
        self.systems = {}  # id -> {"name", "security"}
        self.system_by_name = {}
        self.neighbours = {}  # id -> set(ids)
        self.gates = {}  # sys id -> {dest id: (x, y, z)}
        self.stations = {}  # station name -> (sys id, (x, y, z))
        self.stations_in = {}  # sys id -> [station name]
        self._load(sde)

    def _load(self, sde):
        with _open(sde, "mapSolarSystems.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                sid = int(row["solarSystemID"])
                name = row["solarSystemName"]
                self.systems[sid] = {"name": name, "security": float(row["security"])}
                self.system_by_name.setdefault(name, sid)
                self.neighbours[sid] = set()
                self.gates[sid] = {}
                self.stations_in[sid] = []
        with _open(sde, "mapSolarSystemJumps.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a in self.systems and b in self.systems:
                    self.neighbours[a].add(b)
                    self.neighbours[b].add(a)
        with _open(sde, "staStations.csv.bz2") as fh:
            for row in csv.DictReader(fh):
                sid = int(row["solarSystemID"])
                if sid not in self.systems:
                    continue
                name = row["stationName"]
                pos = (float(row["x"]), float(row["y"]), float(row["z"]))
                if name not in self.stations:
                    self.stations[name] = (sid, pos)
                    self.stations_in[sid].append(name)
        self._load_gates(sde)

    def _load_gates(self, sde):
        with _open(sde, "mapDenormalize.csv.bz2") as fh:
            header = next(csv.reader([fh.readline()]))
            idx = {h: i for i, h in enumerate(header)}
            g_i = idx["groupID"]
            lines = []
            for line in fh:
                parts = line.split(",", g_i + 1)
                if len(parts) > g_i and parts[g_i] == STARGATE_GROUP:
                    lines.append(line)
        for row in csv.reader(lines):
            try:
                sid = int(row[idx["solarSystemID"]])
            except ValueError:
                continue
            if sid not in self.systems:
                continue
            name = row[idx["itemName"]]
            lp, rp = name.find("("), name.rfind(")")
            if lp < 0 or rp < lp:
                continue
            dest = self.system_by_name.get(name[lp + 1:rp].strip())
            if dest is None:
                continue
            pos = (float(row[idx["x"]]), float(row[idx["y"]]), float(row[idx["z"]]))
            self.gates[sid][dest] = pos
        # Make sure every jump has a gate on both sides (fallback: system origin).
        for sid, ns in self.neighbours.items():
            for n in ns:
                self.gates[sid].setdefault(n, (0.0, 0.0, 0.0))
        for sid, gs in self.gates.items():
            for d in gs:
                self.neighbours[sid].add(d)

    def is_zarzakh(self, sid):
        return sid == ZARZAKH_ID or self.systems[sid]["name"] == ZARZAKH_NAME


# ---------------------------------------------------------------------------
# Timing model
# ---------------------------------------------------------------------------

class Ship:
    def __init__(self, align, top_speed, warp_speed, dock_time, gate_time):
        self.align = float(math.ceil(align - 1e-9))
        self.top_speed = top_speed
        self.warp_speed = warp_speed
        self.dock = dock_time
        self.gate = gate_time

    def warp_time(self, distance):
        if distance <= 0:
            return 0.0
        vw = self.warp_speed
        ka = vw
        kd = min(vw / 3.0, 2.0)
        v_drop = min(self.top_speed / 2.0, 100.0)
        v_warp = vw * AU_IN_M
        d_a = AU_IN_M
        d_d = v_warp / kd
        d_min = d_a + d_d
        cruise = 0.0
        if distance < d_min:
            v_warp = distance * ka * kd / (ka + kd)
        else:
            cruise = (distance - d_min) / v_warp
        t_accel = max(0.0, math.log(v_warp / ka) / ka) if v_warp > 0 else 0.0
        if v_drop > 0:
            t_decel = max(0.0, math.log(v_warp / v_drop) / kd) if v_warp > 0 else 0.0
        else:
            t_decel = math.inf
        return t_accel + cruise + t_decel

    def move(self, a, b):
        """Align + warp between two positions in the same system."""
        return self.align + self.warp_time(math.dist(a, b))


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
# Nodes:
#   ("G", sys, dest)  in space at the gate in `sys` leading to `dest`
#   ("L", frm)        in Zarzakh at the gate to `frm`, locked to it (entered now)
#   ("S", station)    docked at station

def node_system(u, node):
    if node[0] == "G":
        return node[1]
    if node[0] == "L":
        return ZARZAKH_ID if ZARZAKH_ID in u.systems else u.system_by_name[ZARZAKH_NAME]
    return u.stations[node[1]][0]


def plan(u, ship, start, end):
    # Resolve start
    if start in u.stations:
        start_node = ("S", start)
    elif start in u.system_by_name:
        sid = u.system_by_name[start]
        ns = sorted(u.gates[sid], key=lambda d: u.systems[d]["name"])
        if not ns:
            start_node = None
        else:
            start_node = ("G", sid, ns[0])
    else:
        raise SystemExit(f"Unknown start: {start}")
    start_sys = (u.stations[start][0] if start in u.stations
                 else u.system_by_name[start])

    if end in u.stations:
        end_station, end_sys = end, u.stations[end][0]
    elif end in u.system_by_name:
        end_station, end_sys = None, u.system_by_name[end]
    else:
        raise SystemExit(f"Unknown end: {end}")

    if end_station is None and start_sys == end_sys:
        return [start_sys], 0.0
    if end_station is not None and start_node == ("S", end_station):
        return [start_sys], 0.0
    if start_node is None:
        raise SystemExit("No route")

    dist = {start_node: 0.0}
    prev = {start_node: None}
    heap = [(0.0, 0, start_node)]
    counter = 1
    goal = None

    def relax(node, t, parent):
        nonlocal counter
        if t < dist.get(node, math.inf):
            dist[node] = t
            prev[node] = parent
            heapq.heappush(heap, (t, counter, node))
            counter += 1

    def is_goal(node):
        if end_station is not None:
            return node == ("S", end_station)
        return node[0] in ("G", "L") and node_system(u, node) == end_sys

    def arrive(frm, to):
        if u.is_zarzakh(to):
            return ("L", frm)
        return ("G", to, frm)

    while heap:
        t, _, node = heapq.heappop(heap)
        if t > dist.get(node, math.inf):
            continue
        if is_goal(node) and node != start_node:
            goal = node
            break
        kind = node[0]
        if kind == "G":
            _, sid, dest = node
            here = u.gates[sid][dest]
            relax(arrive(sid, dest), t + ship.gate, node)
            for d2, pos in u.gates[sid].items():
                if d2 != dest:
                    relax(("G", sid, d2), t + ship.move(here, pos), node)
            for st in u.stations_in[sid]:
                relax(("S", st), t + ship.move(here, u.stations[st][1]) + ship.dock, node)
        elif kind == "L":
            frm = node[1]
            zid = node_system(u, node)
            here = u.gates[zid][frm]
            relax(arrive(zid, frm), t + ship.gate, node)
            for d2, pos in u.gates[zid].items():
                if d2 != frm:
                    leave = max(ship.move(here, pos), ZARZAKH_LOCK)
                    relax(arrive(zid, d2), t + leave + ship.gate, ("G", zid, d2, node))
            # Docking keeps the lock; only useful if the station is the goal.
            if end_station is not None and u.stations[end_station][0] == zid:
                relax(("S", end_station),
                      t + ship.move(here, u.stations[end_station][1]) + ship.dock, node)
        else:
            st = node[1]
            sid, here = u.stations[st]
            base = t + ship.dock
            for d2, pos in u.gates[sid].items():
                relax(("G", sid, d2), base + ship.move(here, pos), node)
            for st2 in u.stations_in[sid]:
                if st2 != st:
                    relax(("S", st2), base + ship.move(here, u.stations[st2][1]) + ship.dock, node)

    if goal is None:
        raise SystemExit("No route found")

    # Reconstruct systems visited
    chain = []
    n = goal
    while n is not None:
        chain.append(n)
        p = prev.get(n)
        if p is not None and p[0] == "G" and len(p) == 4:
            # synthetic hop marker: (G, zid, d2, L-node)
            chain.append(("G", p[1], p[2]))
            p = p[3]
        n = p
    chain.reverse()
    systems = []
    for n in chain:
        s = node_system(u, n)
        if not systems or systems[-1] != s:
            systems.append(s)
    return systems, dist[goal]


def fmt_sec(sec):
    r = round(sec, 1)
    return f"{0.0 if r == 0 else r:.1f}"


def fmt_time(seconds):
    minutes = int(math.ceil(seconds / 60.0 - 1e-9)) if seconds > 0 else 0
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def positive(v):
    x = float(v)
    if not x > 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return x


def non_negative(v):
    x = float(v)
    if not x >= 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return x


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan a hauling route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=positive, required=True)
    p.add_argument("--top-speed", type=non_negative, required=True)
    p.add_argument("--warp-speed", type=positive, required=True)
    p.add_argument("--dock-time", type=positive, required=True)
    p.add_argument("--gate-time", type=positive, required=True)
    p.add_argument("--sde", required=True)
    a = p.parse_args(argv)

    u = Universe(a.sde)
    ship = Ship(a.align, a.top_speed, a.warp_speed, a.dock_time, a.gate_time)
    systems, total = plan(u, ship, a.start, a.end)

    out = [f"START: {a.start}"]
    if a.start in u.stations and not (a.end == a.start):
        out.append("UNDOCK")
    if len(systems) > 1:
        out.append("GO: " + " -> ".join(
            f"{u.systems[s]['name']} ({fmt_sec(u.systems[s]['security'])})" for s in systems))
    if a.end in u.stations and a.end != a.start:
        out.append(f"DOCK: {a.end}")
    out.append(f"DONE: {fmt_time(total)}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
