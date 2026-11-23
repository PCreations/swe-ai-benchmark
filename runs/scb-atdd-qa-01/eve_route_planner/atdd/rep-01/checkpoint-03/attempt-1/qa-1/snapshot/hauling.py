#!/usr/bin/env python3
"""Travel planning in New Eden using the EVE Static Data Export (SDE)."""
import argparse
import bz2
import csv
import heapq
import math
import os
import re
import sys
from collections import defaultdict

AU_IN_M = 149_597_870_700.0
ZARZAKH = "Zarzakh"
ZARZAKH_LOCK_SECONDS = 6 * 3600
PENALTY = 1e7
STARGATE_GROUP_ID = "10"
_GATE_NAME = re.compile(r"^Stargate \((.+)\)$")


# --------------------------------------------------------------------- data

def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if os.path.exists(path):
        return bz2.open(path, "rt", newline="", encoding="utf-8")
    plain = path[:-4] if path.endswith(".bz2") else path
    return open(plain, "rt", newline="", encoding="utf-8")


class Universe:
    def __init__(self, sde_dir):
        self.system_name = {}  # id -> name
        self.system_id = {}  # name -> id
        self.security = {}  # id -> float
        self.adjacent = defaultdict(set)  # id -> {id}
        self.stations = {}  # name -> (system_id, (x, y, z))
        self.gates = defaultdict(dict)  # system_id -> {dest_id: (x, y, z)}
        self._load(sde_dir)

    def _load(self, sde_dir):
        with _open_csv(sde_dir, "mapSolarSystems.csv.bz2") as f:
            for row in csv.DictReader(f):
                sid = int(row["solarSystemID"])
                name = row["solarSystemName"]
                self.system_name[sid] = name
                self.system_id[name] = sid
                self.security[sid] = float(row["security"])

        with _open_csv(sde_dir, "mapSolarSystemJumps.csv.bz2") as f:
            for row in csv.DictReader(f):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a == b:
                    continue
                self.adjacent[a].add(b)
                self.adjacent[b].add(a)

        with _open_csv(sde_dir, "staStations.csv.bz2") as f:
            for row in csv.DictReader(f):
                pos = (float(row["x"]), float(row["y"]), float(row["z"]))
                self.stations[row["stationName"]] = (int(row["solarSystemID"]), pos)

        with _open_csv(sde_dir, "mapDenormalize.csv.bz2") as f:
            reader = csv.reader(f)
            header = next(reader)
            idx = {h: i for i, h in enumerate(header)}
            g_i, s_i, n_i = idx["groupID"], idx["solarSystemID"], idx["itemName"]
            x_i, y_i, z_i = idx["x"], idx["y"], idx["z"]
            for row in reader:
                if row[g_i] != STARGATE_GROUP_ID:
                    continue
                m = _GATE_NAME.match(row[n_i])
                if not m:
                    continue
                dest = self.system_id.get(m.group(1))
                if dest is None:
                    continue
                sid = int(float(row[s_i]))
                self.gates[sid][dest] = (float(row[x_i]), float(row[y_i]), float(row[z_i]))

    def gate_pos(self, system, dest):
        pos = self.gates.get(system, {}).get(dest)
        if pos is None:  # should not happen with a complete SDE
            pos = (0.0, 0.0, 0.0)
        return pos

    def fmt_system(self, sid):
        return f"{self.system_name[sid]} ({self.security[sid]:.1f})"


# --------------------------------------------------------------------- physics

def warp_time(distance, warp_speed, top_speed):
    """Warp duration in seconds for `distance` meters (spec warp model)."""
    if distance <= 0:
        return 0.0
    v_drop = min(top_speed / 2.0, 100.0)
    k_a = warp_speed
    k_d = min(warp_speed / 3.0, 2.0)
    v_warp = warp_speed * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    if distance < d_min:
        v_warp = distance * k_a * k_d / (k_a + k_d)
        t_cruise = 0.0
    else:
        t_cruise = (distance - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a if v_warp > k_a else 0.0
    if v_drop <= 0:
        t_decel = 0.0 if v_warp <= 0 else math.log(v_warp) / k_d
    else:
        t_decel = math.log(v_warp / v_drop) / k_d if v_warp > v_drop else 0.0
    return max(0.0, t_accel) + t_cruise + max(0.0, t_decel)


# --------------------------------------------------------------------- planning

class Planner:
    def __init__(self, uni, align, top_speed, warp_speed, dock_time, gate_time,
                 allowed=None, penalty=None):
        self.uni = uni
        self.allowed = allowed  # optional predicate on system ids
        # optional predicate: entering such a system costs PENALTY seconds,
        # i.e. routes minimise the number of penalised systems first
        self.penalty = penalty
        self.align = float(math.ceil(align))
        self.top_speed = top_speed
        self.warp_speed = warp_speed
        self.dock_time = dock_time
        self.gate_time = gate_time
        self.zarzakh = uni.system_id.get(ZARZAKH)

    def travel(self, a, b):
        return self.align + warp_time(math.dist(a, b), self.warp_speed, self.top_speed)

    def plan(self, start, end):
        """Return (list of system ids visited, total seconds)."""
        uni = self.uni
        # start state
        if start["kind"] == "station":
            s_sys, s_pos = start["system"], start["pos"]
            t0 = self.dock_time
        else:
            s_sys = start["system"]
            neigh = sorted(uni.adjacent[s_sys], key=lambda i: uni.system_name[i])
            s_pos = uni.gate_pos(s_sys, neigh[0]) if neigh else (0.0, 0.0, 0.0)
            t0 = 0.0

        if end["kind"] == "system" and end["system"] == s_sys:
            if start["kind"] == "station":
                return [s_sys], 0.0
            return [s_sys], 0.0

        # node: (system, came_from) ; came_from None for the start node
        start_node = (s_sys, None)
        dist = {start_node: t0}
        enter_time = {start_node: None}
        prev = {start_node: None}
        heap = [(t0, 0, start_node)]
        counter = 1
        best_end = None  # (time, node)

        def pos_of(node):
            sys_id, came = node
            return s_pos if came is None else uni.gate_pos(sys_id, came)

        while heap:
            t, _, node = heapq.heappop(heap)
            if t > dist.get(node, math.inf):
                continue
            if best_end is not None and t >= best_end[0]:
                break
            sys_id, came = node
            here = pos_of(node)

            if end["kind"] == "station" and sys_id == end["system"]:
                arrive = t + self.travel(here, end["pos"]) + self.dock_time
                if best_end is None or arrive < best_end[0]:
                    best_end = (arrive, node)

            for nxt in sorted(uni.adjacent[sys_id]):
                if self.allowed is not None and not self.allowed(nxt):
                    continue
                depart = t + self.travel(here, uni.gate_pos(sys_id, nxt))
                if (sys_id == self.zarzakh and came is not None and nxt != came):
                    entered = enter_time[node]
                    if entered is not None:
                        depart = max(depart, entered + ZARZAKH_LOCK_SECONDS)
                arrive = depart + self.gate_time
                if self.penalty is not None and self.penalty(nxt):
                    arrive += PENALTY
                nnode = (nxt, sys_id)
                if end["kind"] == "system" and nxt == end["system"]:
                    if best_end is None or arrive < best_end[0]:
                        best_end = (arrive, ("END", node, nxt))
                    continue
                if arrive < dist.get(nnode, math.inf):
                    dist[nnode] = arrive
                    enter_time[nnode] = arrive
                    prev[nnode] = node
                    heapq.heappush(heap, (arrive, counter, nnode))
                    counter += 1

        if best_end is None:
            return None, None

        total, last = best_end
        tail = []
        if last[0] == "END":
            tail = [last[2]]
            last = last[1]
        path = []
        node = last
        while node is not None:
            path.append(node[0])
            node = prev[node]
        path.reverse()
        path = path + tail
        if self.penalty is not None:
            n_pen = sum(1 for s in path[1:] if self.penalty(s))
            total -= n_pen * PENALTY
        return path, total


# --------------------------------------------------------------------- CLI

def _positive(name, strict=True):
    def conv(value):
        try:
            v = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number")
        if not math.isfinite(v) or (v <= 0 if strict else v < 0):
            raise argparse.ArgumentTypeError(
                f"{name} must be {'>' if strict else '>='} 0")
        return v
    return conv


def parse_args(argv):
    p = argparse.ArgumentParser(description="Plan a route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=_positive("--align"))
    p.add_argument("--top-speed", type=_positive("--top-speed", strict=False))
    p.add_argument("--warp-speed", type=_positive("--warp-speed"))
    p.add_argument("--dock-time", type=_positive("--dock-time"))
    p.add_argument("--gate-time", type=_positive("--gate-time"))
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)
    if args.config is None:
        missing = [o for o in ("align", "top_speed", "warp_speed", "dock_time",
                               "gate_time") if getattr(args, o) is None]
        if missing:
            p.error("the following arguments are required: " + ", ".join(
                "--" + m.replace("_", "-") for m in missing) + " (or --config)")
        if args.manifest is not None:
            p.error("--manifest requires --config and --ship")
    elif args.ship is None:
        p.error("--ship is required with --config")
    return args


def resolve(uni, name):
    if name in uni.stations:
        sid, pos = uni.stations[name]
        return {"kind": "station", "name": name, "system": sid, "pos": pos}
    if name in uni.system_id:
        return {"kind": "system", "name": name, "system": uni.system_id[name]}
    low = name.lower()
    for st, (sid, pos) in uni.stations.items():
        if st.lower() == low:
            return {"kind": "station", "name": st, "system": sid, "pos": pos}
    for sy, sid in uni.system_id.items():
        if sy.lower() == low:
            return {"kind": "system", "name": sy, "system": sid}
    return None


def format_duration(seconds):
    total_min = int(math.ceil(round(seconds, 6) / 60.0))
    return f"{total_min // 60:02d}:{total_min % 60:02d}"


def parse_contract_args(argv):
    p = argparse.ArgumentParser(prog="hauling.py contracts",
                                description="Plan a contract hauling run.")
    p.add_argument("start")
    p.add_argument("contracts")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--target-iph", type=_positive("--target-iph", strict=False))
    p.add_argument("--max-time", type=_positive("--max-time", strict=False))
    return p.parse_args(argv)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "contracts":
        args = parse_contract_args(argv[1:])
        if not os.path.isdir(args.sde):
            print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
            return 2
        from contracts import run_contracts
        return run_contracts(args)
    if argv and argv[0] == "plan":
        argv = argv[1:]
    args = parse_args(argv)
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    if args.config is not None:
        from cargo import run_hauling
        return run_hauling(args)
    uni = Universe(args.sde)
    start = resolve(uni, args.start)
    if start is None:
        print(f"error: unknown start location: {args.start}", file=sys.stderr)
        return 2
    end = resolve(uni, args.end)
    if end is None:
        print(f"error: unknown end location: {args.end}", file=sys.stderr)
        return 2

    planner = Planner(uni, args.align, args.top_speed, args.warp_speed,
                      args.dock_time, args.gate_time)
    path, total = planner.plan(start, end)
    if path is None:
        print("error: no route found", file=sys.stderr)
        return 1

    out = [f"START: {start['name']}"]
    if start["kind"] == "station":
        out.append("UNDOCK")
    if len(path) > 1:
        out.append("GO: " + " -> ".join(uni.fmt_system(s) for s in path))
    if end["kind"] == "station":
        out.append(f"DOCK: {end['name']}")
    out.append(f"DONE: {format_duration(total)}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
