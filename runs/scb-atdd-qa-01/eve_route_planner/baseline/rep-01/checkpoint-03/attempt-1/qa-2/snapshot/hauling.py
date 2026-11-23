#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH_LOCK_SECONDS = 6 * 3600.0
STARGATE_GROUP = "10"


def fail(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if not os.path.exists(path):
        plain = path[:-4] if path.endswith(".bz2") else path
        if os.path.exists(plain):
            return open(plain, "rt", newline="", encoding="utf-8")
        fail(f"missing SDE file: {path}")
    return bz2.open(path, "rt", newline="", encoding="utf-8")


class Universe:
    def __init__(self, sde_dir):
        self.systems = {}  # id -> dict(name, security)
        self.system_by_name = {}
        self.gates = {}  # system id -> {dest system id: (x,y,z)}
        self.stations = {}  # station id -> dict(name, system, pos)
        self.station_by_name = {}
        self.stations_in_system = {}

        with open_csv(sde_dir, "mapSolarSystems.csv.bz2") as f:
            for row in csv.DictReader(f):
                sid = int(row["solarSystemID"])
                self.systems[sid] = {
                    "name": row["solarSystemName"],
                    "security": float(row["security"]),
                }
                self.system_by_name[row["solarSystemName"]] = sid
                self.gates.setdefault(sid, {})

        jumps = set()
        with open_csv(sde_dir, "mapSolarSystemJumps.csv.bz2") as f:
            for row in csv.DictReader(f):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a in self.systems and b in self.systems:
                    jumps.add((a, b))
                    jumps.add((b, a))

        with open_csv(sde_dir, "staStations.csv.bz2") as f:
            for row in csv.DictReader(f):
                stid = int(row["stationID"])
                sys_id = int(row["solarSystemID"])
                self.stations[stid] = {
                    "name": row["stationName"],
                    "system": sys_id,
                    "pos": (float(row["x"]), float(row["y"]), float(row["z"])),
                }
                self.station_by_name[row["stationName"]] = stid
                self.stations_in_system.setdefault(sys_id, []).append(stid)

        with open_csv(sde_dir, "mapDenormalize.csv.bz2") as f:
            reader = csv.reader(f)
            header = next(reader)
            idx = {h: i for i, h in enumerate(header)}
            gi, si, ni = idx["groupID"], idx["solarSystemID"], idx["itemName"]
            xi, yi, zi = idx["x"], idx["y"], idx["z"]
            for row in reader:
                if row[gi] != STARGATE_GROUP:
                    continue
                name = row[ni]
                if not (name.startswith("Stargate (") and name.endswith(")")):
                    continue
                sys_id = int(row[si])
                dest = self.system_by_name.get(name[len("Stargate ("):-1])
                if dest is None or sys_id not in self.systems:
                    continue
                if (sys_id, dest) not in jumps:
                    continue
                self.gates[sys_id][dest] = (float(row[xi]), float(row[yi]), float(row[zi]))


def warp_time(distance, warp_speed_au, top_speed):
    if distance <= 0:
        return 0.0
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0  # avoid infinite deceleration time for a 0 m/s ship
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if distance < d_min:
        v_warp = distance * k_a * k_d / (k_a + k_d)
    else:
        cruise = (distance - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a if v_warp > k_a else 0.0
    t_decel = math.log(v_warp / v_drop) / k_d if v_warp > v_drop else 0.0
    return t_accel + cruise + t_decel


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def fmt_security(sec):
    if 0.0 < sec < 0.05:
        return "0.1"
    val = math.floor(sec * 10 + 0.5) / 10.0
    if val == 0:
        val = 0.0
    return f"{val:.1f}"


def fmt_time(seconds):
    minutes = int(math.ceil(seconds / 60.0 - 1e-9))
    minutes = max(minutes, 0)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def number_arg(name, allow_zero=False):
    def conv(s):
        try:
            v = float(s)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number")
        if math.isnan(v) or math.isinf(v):
            raise argparse.ArgumentTypeError(f"{name} must be finite")
        if allow_zero and v < 0:
            raise argparse.ArgumentTypeError(f"{name} must be >= 0")
        if not allow_zero and v <= 0:
            raise argparse.ArgumentTypeError(f"{name} must be > 0")
        return v
    return conv


def parse_args(argv):
    p = argparse.ArgumentParser(description="EVE hauling route planner")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=number_arg("--align"))
    p.add_argument("--top-speed", type=number_arg("--top-speed", True))
    p.add_argument("--warp-speed", type=number_arg("--warp-speed"))
    p.add_argument("--dock-time", type=number_arg("--dock-time"))
    p.add_argument("--gate-time", type=number_arg("--gate-time"))
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)
    if args.config is None:
        if args.ship is not None:
            p.error("--ship requires --config")
        missing = [f for f in ("align", "top_speed", "warp_speed", "dock_time", "gate_time")
                   if getattr(args, f) is None]
        if missing:
            p.error("the following arguments are required: " + ", ".join(
                "--" + m.replace("_", "-") for m in missing))
    elif args.ship is None:
        p.error("--ship is required with --config")
    return args


def resolve(uni, name):
    """Return ('station', id) or ('system', id) or None."""
    if name in uni.station_by_name:
        return "station", uni.station_by_name[name]
    if name in uni.system_by_name:
        return "system", uni.system_by_name[name]
    low = name.strip().lower()
    for n, sid in uni.station_by_name.items():
        if n.lower() == low:
            return "station", sid
    for n, sid in uni.system_by_name.items():
        if n.lower() == low:
            return "system", sid
    return None


def plan(uni, start, end, args, allowed=None, lock0=None, lock_rem0=0.0, entry=None):
    """Time-dependent Dijkstra over in-space positions.

    Locations: ('gate', system, dest)  in space at the gate of `system` leading to `dest`
               ('station', station_id) docked
               ('goal', ...)           terminal pseudo-location
    State key: (location, zarzakh_lock_origin). The lock origin is only set
    while inside Zarzakh after entering through a gate.
    lock0/lock_rem0 give an initial Zarzakh lock (gate origin, seconds left).
    Returns (total_seconds, system_path, docks_at_end, end_lock) or None,
    where end_lock is None or (gate origin, seconds left) on arrival.
    """
    align = math.ceil(args.align - 1e-9)
    dock = args.dock_time
    gate = args.gate_time
    zarzakh = uni.system_by_name.get("Zarzakh")
    start_kind, start_id = start
    end_kind, end_id = end

    if lock0 is not None and lock_rem0 <= 0:
        lock0 = None
    if start_kind == "station":
        start_sys = uni.stations[start_id]["system"]
        start_loc = ("station", start_id)
    else:
        start_sys = start_id
        neigh = list(uni.gates[start_sys])
        if lock0 is not None and lock0 in uni.gates[start_sys]:
            start_loc = ("gate", start_sys, lock0)
        elif entry is not None and entry in uni.gates[start_sys]:
            start_loc = ("gate", start_sys, entry)
        elif neigh:
            first = min(neigh, key=lambda d: uni.systems[d]["name"])
            start_loc = ("gate", start_sys, first)
        else:
            start_loc = ("space", start_sys)

    if start_sys != zarzakh:
        lock0 = None
    keep = (lock0, lock_rem0) if lock0 is not None else None
    if end_kind == "system" and start_sys == end_id:
        return 0.0, [start_sys], False, keep
    if end_kind == "station" and start_loc == ("station", end_id):
        return 0.0, [start_sys], True, keep

    def loc_system(loc):
        return uni.stations[loc[1]]["system"] if loc[0] == "station" else loc[1]

    def loc_pos(loc):
        if loc[0] == "station":
            return uni.stations[loc[1]]["pos"]
        if loc[0] == "gate":
            return uni.gates[loc[1]][loc[2]]
        return None

    def wt(a, b):
        return warp_time(dist(a, b), args.warp_speed, args.top_speed)

    start_state = (start_loc, lock0)
    best = {start_state: 0.0}
    prev = {start_state: None}
    lock_start_of = {start_state: (lock_rem0 - ZARZAKH_LOCK_SECONDS) if lock0 is not None else 0.0}
    counter = 0
    heap = [(0.0, counter, start_state)]
    goal_state = goal_time = None

    while heap:
        t, _, state = heapq.heappop(heap)
        if t > best.get(state, math.inf):
            continue
        loc, lock = state
        if loc[0] == "goal":
            goal_state, goal_time = state, t
            break
        lock_start = lock_start_of[state]
        sys_id = loc_system(loc)
        pos = loc_pos(loc)

        def push(nloc, nlock, nt, nlock_start):
            nonlocal counter
            key = (nloc, nlock)
            if nt < best.get(key, math.inf):
                best[key] = nt
                prev[key] = state
                lock_start_of[key] = nlock_start
                counter += 1
                heapq.heappush(heap, (nt, counter, key))

        depart = t + (dock if loc[0] == "station" else 0.0)  # undock if docked

        for dest, gpos in uni.gates[sys_id].items():
            if loc[0] == "gate" and loc[2] == dest:
                jump_at = t  # already sitting on this gate
            elif pos is None:
                continue
            else:
                jump_at = depart + align + wt(pos, gpos)
            if sys_id == zarzakh and lock is not None and dest != lock:
                jump_at = max(jump_at, lock_start + ZARZAKH_LOCK_SECONDS)
            if allowed is not None and not allowed(dest):
                continue
            arrive = jump_at + gate
            if end_kind == "system" and dest == end_id:
                if dest == zarzakh:
                    push(("goal", sys_id, dest), sys_id, arrive, arrive)
                else:
                    push(("goal", sys_id, dest), None, arrive, 0.0)
                continue
            if sys_id not in uni.gates.get(dest, {}):
                continue  # no return gate known
            nloc = ("gate", dest, sys_id)
            if dest == zarzakh:
                push(nloc, sys_id, arrive, arrive)
            else:
                push(nloc, None, arrive, 0.0)

        if pos is not None:
            for stid in uni.stations_in_system.get(sys_id, ()):
                if loc == ("station", stid):
                    continue
                arrive = depart + align + wt(pos, uni.stations[stid]["pos"]) + dock
                if end_kind == "station" and stid == end_id:
                    push(("goal", "station", stid), lock, arrive, lock_start)
                else:
                    push(("station", stid), lock, arrive, lock_start)

    if goal_state is None:
        return None

    states = []
    s = goal_state
    while s is not None:
        states.append(s)
        s = prev[s]
    states.reverse()
    path = [start_sys]
    for st in states[1:]:
        loc = st[0]
        if loc[0] == "goal":
            if loc[1] != "station":
                path.append(loc[2])
            continue
        sid = loc_system(loc)
        if loc[0] == "gate" or sid != path[-1]:
            if sid != path[-1] or loc[0] == "gate":
                path.append(sid)
    end_lock = None
    if goal_state[1] is not None:
        rem = lock_start_of[goal_state] + ZARZAKH_LOCK_SECONDS - goal_time
        if rem > 0:
            end_lock = (goal_state[1], rem)
    return goal_time, path, end_kind == "station", end_lock


def parse_contract_args(argv):
    p = argparse.ArgumentParser(prog="hauling.py contracts",
                                description="EVE contract hauling planner")
    p.add_argument("start")
    p.add_argument("contracts")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--target-iph", type=number_arg("--target-iph", True))
    p.add_argument("--max-time", type=int)
    args = p.parse_args(argv)
    if args.max_time is not None and args.max_time < 0:
        p.error("--max-time must be >= 0")
    return args


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "contracts":
        args = parse_contract_args(argv[1:])
        if not os.path.isdir(args.sde):
            fail(f"SDE directory not found: {args.sde}")
        from contracts import run_contracts
        run_contracts(args)
        return
    if argv and argv[0] == "plan":
        argv = argv[1:]
    args = parse_args(argv)
    if not os.path.isdir(args.sde):
        fail(f"SDE directory not found: {args.sde}")
    if args.config is not None or args.manifest is not None:
        from cargo import run_manifest
        run_manifest(args)
        return
    uni = Universe(args.sde)

    start = resolve(uni, args.start)
    if start is None:
        fail(f"unknown start location: {args.start}")
    end = resolve(uni, args.end)
    if end is None:
        fail(f"unknown end location: {args.end}")

    result = plan(uni, start, end, args)
    if result is None:
        fail(f"no route found from {args.start} to {args.end}")
    total, path, docks, _ = result

    if start[0] == "station":
        lines = [f"START: {uni.stations[start[1]]['name']}"]
        if total > 0:
            lines.append("UNDOCK")
    else:
        lines = [f"START: {uni.systems[start[1]]['name']}"]
    if len(path) > 1:
        lines.append("GO: " + " -> ".join(
            f"{uni.systems[s]['name']} ({fmt_security(uni.systems[s]['security'])})"
            for s in path))
    if docks:
        lines.append(f"DOCK: {uni.stations[end[1]]['name']}")
    lines.append(f"DONE: {fmt_time(total)}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
