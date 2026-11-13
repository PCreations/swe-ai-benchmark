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


def sec_class(sec):
    """'high', 'low' or 'null' based on displayed (rounded) security."""
    r = float(format_security(sec))
    if r >= 0.5:
        return "high"
    if r > 0.0:
        return "low"
    return "null"


def plan(uni, start, end, args, freighter=False):
    """Return (total_seconds, [system ids along route]) or None.

    For freighters, null-sec systems are never entered and low-sec system
    entries are minimised before time (so low-sec is used only when needed).
    """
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
    INF = (math.inf, math.inf)
    best = {start_state: (0, 0.0)}
    prev = {start_state: None}
    counter = 0
    heap = [(0, 0.0, counter, start_state)]
    goal_state = None
    while heap:
        pen, t, _, state = heapq.heappop(heap)
        if best.get(state, INF) < (pen, t):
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
                extra = 0
                if freighter:
                    cls = sec_class(uni.systems[g["dest_system"]]["security"])
                    if cls == "null":
                        arrive = None
                    elif cls == "low":
                        extra = 1
                if arrive is None:
                    pass
                elif g["dest_system"] == zarzakh:
                    ns = (("g", g["dest_gate"]), g["dest_gate"], arrive + ZARZAKH_LOCK)
                else:
                    ns = (("g", g["dest_gate"]), None, None)
                if arrive is not None:
                    moves.append((arrive, ns, extra))
        for mv in moves:
            nt, ns = mv[0], mv[1]
            npen = pen + (mv[2] if len(mv) > 2 else 0)
            if (npen, nt) < best.get(ns, INF):
                best[ns] = (npen, nt)
                prev[ns] = state
                counter += 1
                heapq.heappush(heap, (npen, nt, counter, ns))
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
    return best[goal_state][1], systems


def plan_multi(uni, start, targets, args, freighter=False):
    """Single-source routing to many targets.

    Returns {target: (seconds, [system ids])} for every reachable target.
    Semantics match `plan` for each individual target.
    """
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
    result = {}
    pending_sys = {}   # system id -> [targets]
    pending_st = {}    # station id -> [targets]
    st_by_sys = {}     # system id -> set of target station ids
    for tg in set(targets):
        if tg == start or (tg[0] == "system" and tg[1] == start_sys):
            result[tg] = (0.0, [start_sys])
        elif tg[0] == "system":
            pending_sys.setdefault(tg[1], []).append(tg)
        else:
            pending_st.setdefault(tg[1], []).append(tg)
            st_by_sys.setdefault(uni.stations[tg[1]]["system"], set()).add(tg[1])
    remaining = sum(len(v) for v in pending_sys.values()) + \
        sum(len(v) for v in pending_st.values())
    if remaining == 0:
        return result

    if start[0] == "station":
        start_loc = ("d", start[1])
    else:
        gates = uni.system_gates.get(start[1], [])
        if not gates:
            return result
        start_loc = ("g", min(gates, key=lambda g: uni.systems[
            uni.gates[g]["dest_system"]]["name"]))

    start_state = (start_loc, None, None)
    INF = (math.inf, math.inf)
    best = {start_state: (0, 0.0)}
    prev = {start_state: None}
    counter = 0
    heap = [(0, 0.0, counter, start_state)]

    def backtrack(state):
        path = []
        s = state
        while s is not None:
            path.append(s)
            s = prev[s]
        path.reverse()
        systems = []
        for st in path:
            sid = loc_system(st[0])
            if not systems or systems[-1] != sid:
                systems.append(sid)
        return systems

    while heap and remaining > 0:
        pen, t, _, state = heapq.heappop(heap)
        if best.get(state, INF) < (pen, t):
            continue
        loc, lock_gate, lock_exp = state
        sys_id = loc_system(loc)
        if sys_id in pending_sys:
            systems = backtrack(state)
            for tg in pending_sys.pop(sys_id):
                result[tg] = (t, systems)
                remaining -= 1
        if loc[0] == "d" and loc[1] in pending_st:
            systems = backtrack(state)
            for tg in pending_st.pop(loc[1]):
                result[tg] = (t, systems)
                remaining -= 1
        if remaining == 0:
            break
        moves = []
        if loc[0] == "d":
            moves.append((t + dock, (("s", loc[1]), lock_gate, lock_exp), 0))
        else:
            here = loc_pos(loc)
            if loc[0] == "s":
                moves.append((t + dock, (("d", loc[1]), lock_gate, lock_exp), 0))
            for gid in uni.system_gates.get(sys_id, []):
                if ("g", gid) == loc:
                    continue
                cost = align + warp_time(dist(here, uni.gates[gid]["pos"]),
                                         args.warp_speed, args.top_speed)
                moves.append((t + cost, (("g", gid), lock_gate, lock_exp), 0))
            for stid in st_by_sys.get(sys_id, ()):
                if loc == ("s", stid) or stid not in pending_st:
                    continue
                cost = align + warp_time(dist(here, uni.stations[stid]["pos"]),
                                         args.warp_speed, args.top_speed)
                moves.append((t + cost, (("s", stid), lock_gate, lock_exp), 0))
            if loc[0] == "g":
                g = uni.gates[loc[1]]
                depart = t
                if sys_id == zarzakh and lock_gate is not None and lock_gate != loc[1]:
                    depart = max(t, lock_exp)
                arrive = depart + gate_t
                extra = 0
                if freighter:
                    cls = sec_class(uni.systems[g["dest_system"]]["security"])
                    if cls == "null":
                        arrive = None
                    elif cls == "low":
                        extra = 1
                if arrive is not None:
                    if g["dest_system"] == zarzakh:
                        ns = (("g", g["dest_gate"]), g["dest_gate"], arrive + ZARZAKH_LOCK)
                    else:
                        ns = (("g", g["dest_gate"]), None, None)
                    moves.append((arrive, ns, extra))
        for nt, ns, extra in moves:
            npen = pen + extra
            if (npen, nt) < best.get(ns, INF):
                best[ns] = (npen, nt)
                prev[ns] = state
                counter += 1
                heapq.heappush(heap, (npen, nt, counter, ns))
    return result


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


def fmt_m3(v):
    return "{:,.2f} m3".format(v + 0.0)


def _err(msg):
    print("ERROR: %s" % msg, file=sys.stderr)
    return 1


def _load_yaml(path):
    import yaml
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _cfg_num(d, key, pred, where):
    if not isinstance(d, dict) or key not in d or d[key] is None:
        raise ValueError("missing '%s' in %s" % (key, where))
    v = d[key]
    if isinstance(v, bool):
        raise ValueError("invalid '%s' in %s" % (key, where))
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("invalid '%s' in %s" % (key, where))
    if math.isnan(f) or math.isinf(f) or not pred(f):
        raise ValueError("invalid '%s' in %s" % (key, where))
    return f


def _cargo_num(v, where):
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("invalid cargo in %s" % where)
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("invalid cargo in %s" % where)
    if math.isnan(f) or math.isinf(f) or f < 0:
        raise ValueError("invalid cargo in %s" % where)
    return f


def load_config(path, ship_name):
    cfg = _load_yaml(path)
    if not isinstance(cfg, dict):
        raise ValueError("invalid config")
    ships = cfg.get("ships") or {}
    if not isinstance(ships, dict) or ship_name not in ships:
        raise ValueError("unknown ship '%s'" % ship_name)
    ship = ships[ship_name]
    where = "ship '%s'" % ship_name
    if not isinstance(ship, dict):
        raise ValueError("invalid %s" % where)
    stype = str(ship.get("type", "") or "")
    info = {
        "type": stype,
        "align": _cfg_num(ship, "align", lambda f: f > 0, where),
        "top_speed": _cfg_num(ship, "top_speed", lambda f: f >= 0, where),
        "warp_speed": _cfg_num(ship, "warp_speed", lambda f: f > 0, where),
        "cargo_size": _cfg_num(ship, "cargo_size", lambda f: f >= 0, where),
    }
    times = cfg.get("times") or {}
    info["dock"] = _cfg_num(times, "dock", lambda f: f > 0, "times")
    info["gate"] = _cfg_num(times, "gate", lambda f: f > 0, "times")
    info["move_cargo"] = _cfg_num(times, "move_cargo", lambda f: f > 0, "times")
    return info


def load_manifest(path):
    if path is None:
        return 0.0, []
    m = _load_yaml(path)
    if m is None:
        return 0.0, []
    if not isinstance(m, dict):
        raise ValueError("invalid manifest")
    start_cargo = _cargo_num(m.get("start_cargo"), "start_cargo") or 0.0
    wps = m.get("waypoints") or []
    if not isinstance(wps, list):
        raise ValueError("invalid waypoints")
    out = []
    for i, w in enumerate(wps):
        if isinstance(w, str):
            out.append((w, None))
            continue
        if not isinstance(w, dict) or not w.get("name"):
            raise ValueError("invalid waypoint #%d" % (i + 1))
        out.append((str(w["name"]), _cargo_num(w.get("cargo"), "waypoint #%d" % (i + 1))))
    return start_cargo, out


class Hauler:
    def __init__(self, uni, args, freighter, move_cargo):
        self.uni = uni
        self.args = args
        self.freighter = freighter
        self.move_cargo = move_cargo
        self.cache = {}

    def route(self, a, b):
        key = (a, b)
        if key not in self.cache:
            res = plan(self.uni, a, b, self.args, self.freighter)
            self.cache[key] = res
        return self.cache[key]

    def name(self, loc):
        if loc[0] == "station":
            return self.uni.stations[loc[1]]["name"]
        return self.uni.systems[loc[1]]["name"]

    def evaluate(self, origin, stops, end, first):
        """stops: list of (loc, amount or None). Returns (key, ops, time)."""
        ops = []
        t = 0.0
        hold = 0.0
        cargo_jumps = 0
        cur = origin
        docked = origin[0] == "station"
        seq = list(stops) + [(end, "UNLOAD")]
        for loc, amt in seq:
            if loc != cur:
                res = self.route(cur, loc)
                if res is None:
                    return None
                rt, systems = res
                if rt <= 0:
                    cur = loc
                    systems = []
                if rt > 0 and docked:
                    ops.append("UNDOCK")
                if len(systems) > 1:
                    ops.append("GO: " + " -> ".join(
                        "%s (%s)" % (self.uni.systems[s]["name"],
                                     format_security(self.uni.systems[s]["security"]))
                        for s in systems))
                    if hold > 0:
                        cargo_jumps += len(systems) - 1
                if rt > 0:
                    t += rt
                    docked = loc[0] == "station"
                    if docked:
                        ops.append("DOCK: %s" % self.name(loc))
                cur = loc
            if amt == "UNLOAD":
                if hold > 0:
                    ops.append("UNLOAD: %s" % fmt_m3(hold))
                    t += self.move_cargo
            elif amt:
                ops.append("LOAD: %s" % fmt_m3(amt))
                t += self.move_cargo
                hold += amt
        names = tuple(self.name(l) for l, _ in stops)
        return (t, cargo_jumps, names), ops, t

    def best_trip(self, origin, stops, end, ordered=False):
        import itertools
        if ordered:
            r = self.evaluate(origin, list(stops), end, False)
            return r
        best = None
        fixed = []
        rest = list(stops)
        if rest and rest[0][0] == origin:
            fixed = [rest.pop(0)]
        perms = itertools.permutations(rest) if len(rest) <= 6 else [tuple(rest)]
        for p in perms:
            r = self.evaluate(origin, fixed + list(p), end, False)
            if r is None:
                continue
            if best is None or r[0] < best[0]:
                best = r
        return best


def run_manifest(uni, start, end, args, ship, start_cargo, waypoints):
    hauler = Hauler(uni, args, ship["type"].strip().lower() == "freighter",
                    ship["move_cargo"])
    cap = ship["cargo_size"]
    # Resolve waypoint locations.
    wps = []
    for name, cargo in waypoints:
        loc = uni.resolve(name)
        if loc is None:
            raise ValueError("unknown waypoint '%s'" % name)
        wps.append([loc, cargo, cargo or 0.0])  # loc, declared, remaining
    remaining_start = start_cargo
    total = start_cargo + sum(w[2] for w in wps)
    if total > 0 and cap <= 0:
        raise ValueError("ship has no cargo capacity")
    eps = 1e-9
    out = ["START: %s" % hauler.name(start)]
    total_time = 0.0
    moved = 0.0
    trip = 1
    origin = start
    while True:
        free = cap
        stops = []
        # Waypoints first (finish waypoints as early as possible).
        wp_allocs = []
        for w in wps:
            take = 0.0
            if w[2] > eps and free > eps:
                take = min(w[2], free)
                free -= take
            wp_allocs.append(take)
        s_take = 0.0
        if remaining_start > eps and free > eps:
            s_take = min(remaining_start, free)
            free -= s_take
        if s_take > 0 or trip == 1:
            stops.append((start, s_take))
        for w, take in zip(wps, wp_allocs):
            if take > 0 or (trip == 1 and w[1] is None):
                stops.append((w[0], take))
        res = hauler.best_trip(origin, stops, end, ordered=(trip == 1))
        if res is None:
            raise LookupError("no route found")
        _, ops, t = res
        if trip > 1:
            out.append("[--- TRIP %d ---]" % trip)
        out.extend(ops)
        total_time += t
        loaded = s_take + sum(wp_allocs)
        moved += loaded
        remaining_start -= s_take
        for w, take in zip(wps, wp_allocs):
            w[2] -= take
        if remaining_start <= eps and all(w[2] <= eps for w in wps):
            break
        if loaded <= eps:
            raise ValueError("unable to move cargo")
        origin = end
        trip += 1
    out.append("DONE: %s" % format_time(total_time))
    if moved > 0:
        out.append("MOVED: %s" % fmt_m3(moved))
    return out


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------

DEFAULT_EHP = {"deep space transport": 60000.0, "freighter": 300000.0}


def _norm_type(t):
    return " ".join(str(t or "").strip().lower().replace("_", " ").replace("-", " ").split())


def _opt_num(d, key, where):
    if not isinstance(d, dict) or d.get(key) is None:
        return None
    v = d[key]
    if isinstance(v, bool):
        raise ValueError("invalid '%s' in %s" % (key, where))
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("invalid '%s' in %s" % (key, where))
    if math.isnan(f) or math.isinf(f):
        raise ValueError("invalid '%s' in %s" % (key, where))
    return f


def load_contract_config(path):
    cfg = _load_yaml(path)
    if not isinstance(cfg, dict):
        raise ValueError("invalid config")
    ships = cfg.get("ships") or {}
    if not isinstance(ships, dict) or not ships:
        raise ValueError("no ships in config")
    out = []
    for name in ships:
        ship = ships[name]
        where = "ship '%s'" % name
        if not isinstance(ship, dict):
            raise ValueError("invalid %s" % where)
        stype = _norm_type(ship.get("type"))
        info = {
            "name": str(name),
            "type": stype,
            "align": _cfg_num(ship, "align", lambda f: f > 0, where),
            "top_speed": _cfg_num(ship, "top_speed", lambda f: f >= 0, where),
            "warp_speed": _cfg_num(ship, "warp_speed", lambda f: f > 0, where),
            "cargo_size": _cfg_num(ship, "cargo_size", lambda f: f >= 0, where),
        }
        ehp = _opt_num(ship, "ehp", where)
        if ehp is None:
            ehp = DEFAULT_EHP.get(stype)
        info["ehp"] = ehp
        out.append(info)
    times = cfg.get("times") or {}
    tm = {
        "dock": _cfg_num(times, "dock", lambda f: f > 0, "times"),
        "gate": _cfg_num(times, "gate", lambda f: f > 0, "times"),
        "move_cargo": _cfg_num(times, "move_cargo", lambda f: f > 0, "times"),
    }
    limits = {
        "min_isk_per_jump": _opt_num(cfg, "min_isk_per_jump", "config"),
        "max_isk_per_ehp": _opt_num(cfg, "max_isk_per_ehp", "config"),
    }
    return out, tm, limits


def _isk_val(v, key, lineno):
    if v is None:
        return 0.0
    if isinstance(v, bool):
        raise ValueError("invalid '%s' on contract line %d" % (key, lineno))
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("invalid '%s' on contract line %d" % (key, lineno))
    if math.isnan(f) or math.isinf(f):
        raise ValueError("invalid '%s' on contract line %d" % (key, lineno))
    return f


def load_contracts(path):
    import json
    out = []
    with open(path, encoding="utf-8") as f:
        idx = 0
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                raise ValueError("invalid JSON on contract line %d" % lineno)
            if not isinstance(d, dict):
                raise ValueError("invalid contract on line %d" % lineno)
            idx += 1
            out.append({
                "id": idx,
                "start": str(d.get("start", "")),
                "end": str(d.get("end", "")),
                "collateral": _isk_val(d.get("collateral"), "collateral", lineno),
                "m3": _isk_val(d.get("m3"), "m3", lineno),
                "value": _isk_val(d.get("actual_value"), "actual_value", lineno),
                "reward": _isk_val(d.get("reward"), "reward", lineno),
                "issuer": str(d.get("issuer", "")),
            })
    return out


def _dec(x):
    from decimal import Decimal
    if isinstance(x, Decimal):
        return x
    return Decimal(repr(float(x)))


def fmt_isk(x, scale=1):
    """Bankers-rounded ISK amount with two decimals, divided by `scale`."""
    from decimal import Decimal, ROUND_HALF_EVEN
    d = _dec(x) / Decimal(scale)
    q = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    if q == 0:
        q = abs(q)
    return "{:.2f}".format(q)


class ContractPlanner:
    def __init__(self, uni, base, ship, times, limits, contracts, max_time, target_iph):
        self.uni = uni
        self.base = base
        self.ship = ship
        self.move_cargo = times["move_cargo"]
        self.args = argparse.Namespace(align=ship["align"], top_speed=ship["top_speed"],
                                       warp_speed=ship["warp_speed"],
                                       dock_time=times["dock"], gate_time=times["gate"])
        self.freighter = ship["type"] == "freighter"
        self.cap = ship["cargo_size"]
        self.max_value = None
        if limits["max_isk_per_ehp"] is not None and ship["type"] != "blockade runner" \
                and ship["ehp"] is not None:
            self.max_value = limits["max_isk_per_ehp"] * ship["ehp"]
        self.min_ipj = limits["min_isk_per_jump"]
        self.max_time = None if max_time is None else max_time * 60.0
        self.target_iph = target_iph
        self.contracts = contracts
        self.dist = {}

    def compute_distances(self, locs):
        locs = list(dict.fromkeys(locs))
        for a in locs:
            res = plan_multi(self.uni, a, locs, self.args, self.freighter)
            for b in locs:
                self.dist[(a, b)] = res.get(b)

    def leg(self, a, b):
        if a == b:
            return (0.0, [])
        return self.dist.get((a, b))

    def simulate(self, events):
        """events: list of (loc, 'L'|'U', contract). Returns stats or None."""
        eps = 1e-6
        cur = self.base
        t = 0.0
        jumps = 0
        hold_m3 = 0.0
        hold_val = 0.0
        for loc, kind, c in events:
            if loc != cur:
                lg = self.leg(cur, loc)
                if lg is None:
                    return None
                t += lg[0]
                jumps += max(0, len(lg[1]) - 1)
                cur = loc
            t += self.move_cargo
            if kind == "L":
                hold_m3 += c["m3"]
                hold_val += c["value"]
                if hold_m3 > self.cap + eps:
                    return None
                if self.max_value is not None and hold_val > self.max_value + eps:
                    return None
            else:
                hold_m3 -= c["m3"]
                hold_val -= c["value"]
        work_time = t
        if self.max_time is not None and work_time > self.max_time + 1e-9:
            return None
        lg = self.leg(cur, self.base)
        if lg is None:
            return None
        t += lg[0]
        jumps += max(0, len(lg[1]) - 1)
        return {"time": t, "work": work_time, "jumps": jumps}

    def iph(self, profit, seconds):
        if seconds <= 0:
            return math.inf
        return profit / (seconds / 3600.0)

    def solve(self):
        cands = []
        for c in self.contracts:
            if c["m3"] > self.cap + 1e-6:
                continue
            if self.max_value is not None and c["value"] > self.max_value + 1e-6:
                continue
            cands.append(c)
        self.compute_distances([self.base] + [c["s_loc"] for c in cands]
                               + [c["e_loc"] for c in cands])
        cands.sort(key=lambda c: (-c["reward"], c["issuer"], c["id"]))
        events = []
        stats = {"time": 0.0, "work": 0.0, "jumps": 0}
        chosen = []
        profit = 0.0
        for c in cands:
            best = None
            n = len(events)
            for i in range(n + 1):
                for j in range(i, n + 1):
                    ev = events[:i] + [(c["s_loc"], "L", c)] + events[i:j] + \
                        [(c["e_loc"], "U", c)] + events[j:]
                    st = self.simulate(ev)
                    if st is None:
                        continue
                    key = (st["time"], st["jumps"])
                    if best is None or key < best[0]:
                        best = (key, ev, st)
            if best is None:
                continue
            _, ev, st = best
            added = st["jumps"] - stats["jumps"]
            if self.min_ipj is not None and added > 0 and \
                    c["reward"] / added < self.min_ipj - 1e-9:
                continue
            new_profit = profit + c["reward"]
            if self.target_iph is not None and \
                    self.iph(new_profit, st["time"]) < self.target_iph * 1e6 - 1e-6:
                continue
            events, stats, profit = ev, st, new_profit
            chosen.append(c)
        if not chosen:
            return None
        events = self.improve(events)
        stats = self.simulate(events)
        return {"events": events, "stats": stats, "profit": profit, "chosen": chosen}

    def improve(self, events):
        """Relocate single events while it reduces total time."""
        def key(ev):
            st = self.simulate(ev)
            return None if st is None else (st["time"], st["jumps"])
        cur_key = key(events)
        improved = True
        rounds = 0
        while improved and rounds < 50:
            improved = False
            rounds += 1
            for i in range(len(events)):
                e = events[i]
                rest = events[:i] + events[i + 1:]
                for j in range(len(rest) + 1):
                    if j == i:
                        continue
                    cand = rest[:j] + [e] + rest[j:]
                    if not self._valid_order(cand):
                        continue
                    k = key(cand)
                    if k is not None and k < cur_key:
                        events, cur_key, improved = cand, k, True
                        break
                if improved:
                    break
        return events

    @staticmethod
    def _valid_order(events):
        loaded = set()
        for _, kind, c in events:
            if kind == "L":
                loaded.add(c["id"])
            elif c["id"] not in loaded:
                return False
        return True

    def name(self, loc):
        if loc[0] == "station":
            return self.uni.stations[loc[1]]["name"]
        return self.uni.systems[loc[1]]["name"]

    def render(self, result):
        uni = self.uni
        out = ["SHIP: %s" % self.ship["name"], "START: %s" % self.name(self.base)]
        cur = self.base
        docked = cur[0] == "station"
        held = {}
        moved = 0.0

        def travel(dest):
            nonlocal cur, docked
            if dest == cur:
                return
            rt, systems = self.leg(cur, dest)
            if rt > 0 and docked:
                out.append("UNDOCK")
            if len(systems) > 1:
                out.append("GO: " + " -> ".join(
                    "%s (%s)" % (uni.systems[s]["name"],
                                 format_security(uni.systems[s]["security"]))
                    for s in systems))
                for cid in held:
                    held[cid] += len(systems) - 1
            if rt > 0:
                docked = dest[0] == "station"
                if docked:
                    out.append("DOCK: %s" % self.name(dest))
            cur = dest

        for loc, kind, c in result["events"]:
            travel(loc)
            if kind == "L":
                held[c["id"]] = 0
                moved += c["m3"]
                out.append("LOAD %s (id=%d): %sM ISK | %s" % (
                    c["issuer"], c["id"], fmt_isk(c["reward"], 10 ** 6), fmt_m3(c["m3"])))
            else:
                j = held.pop(c["id"], 0)
                out.append("UNLOAD %s (id=%d): %d Jumps | %s" % (
                    c["issuer"], c["id"], j, fmt_m3(c["m3"])))
        travel(self.base)
        st = result["stats"]
        profit = result["profit"]
        from decimal import Decimal
        pd = _dec(profit)
        out.append("DONE: %s" % format_time(st["time"]))
        out.append("MOVED: %s" % fmt_m3(moved))
        out.append("NUM CONTRACTS: %d" % len(result["chosen"]))
        out.append("PROFIT: %sM" % fmt_isk(pd, 10 ** 6))
        out.append("ISK/M3: %s" % fmt_isk(pd / _dec(moved) if moved > 0 else pd))
        out.append("ISK/Jump: %sM" % fmt_isk(
            pd / Decimal(st["jumps"]) if st["jumps"] > 0 else pd, 10 ** 6))
        secs = _dec(st["time"])
        out.append("ISK/Hour: %sM" % fmt_isk(
            pd * Decimal(3600) / secs if secs > 0 else pd, 10 ** 6))
        return out


def contracts_main(argv):
    p = argparse.ArgumentParser(prog="hauling.py contracts",
                                description="Plan contract hauling")
    p.add_argument("start")
    p.add_argument("contracts")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--target-iph", type=_num(lambda f: f >= 0, "must be >= 0"))
    p.add_argument("--max-time", type=_num(lambda f: f > 0, "must be > 0"))
    args = p.parse_args(argv)
    try:
        ships, times, limits = load_contract_config(args.config)
        contracts = load_contracts(args.contracts)
    except (OSError, ValueError) as e:
        return _err(str(e))
    except Exception as e:  # yaml errors
        return _err("invalid yaml: %s" % e)
    uni = Universe(args.sde)
    base = uni.resolve(args.start)
    if base is None:
        return _err("unknown start '%s'" % args.start)
    valid = []
    for c in contracts:
        s = uni.resolve(c["start"])
        e = uni.resolve(c["end"])
        if s is None or e is None:
            continue
        c["s_loc"], c["e_loc"] = s, e
        valid.append(c)
    best = None
    for ship in ships:
        planner = ContractPlanner(uni, base, ship, times, limits, valid,
                                  args.max_time, args.target_iph)
        res = planner.solve()
        if res is None:
            continue
        key = (-res["profit"], res["stats"]["time"], -(ship["ehp"] or 0.0), ship["name"])
        if best is None or key < best[0]:
            best = (key, planner, res)
    if best is None:
        print("No Good Contracts")
        return 0
    print("\n".join(best[1].render(best[2])))
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "contracts":
        return contracts_main(argv[1:])
    if argv and argv[0] == "plan":
        argv = argv[1:]
    p = argparse.ArgumentParser(description="EVE hauling route planner")
    p.add_argument("start")
    p.add_argument("end")
    pos = _num(lambda f: f > 0, "must be > 0")
    p.add_argument("--align", type=pos)
    p.add_argument("--top-speed", type=_num(lambda f: f >= 0, "must be >= 0"))
    p.add_argument("--warp-speed", type=pos)
    p.add_argument("--dock-time", type=pos)
    p.add_argument("--gate-time", type=pos)
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    config_mode = args.config is not None or args.ship is not None \
        or args.manifest is not None
    ship = None
    if config_mode:
        if args.config is None or args.ship is None:
            p.error("--config and --ship are required in manifest mode")
        try:
            ship = load_config(args.config, args.ship)
            start_cargo, waypoints = load_manifest(args.manifest)
        except (OSError, ValueError) as e:
            return _err(str(e))
        except Exception as e:  # yaml errors
            return _err("invalid yaml: %s" % e)
        args.align = ship["align"]
        args.top_speed = ship["top_speed"]
        args.warp_speed = ship["warp_speed"]
        args.dock_time = ship["dock"]
        args.gate_time = ship["gate"]
    else:
        missing = [n for n in ("align", "top_speed", "warp_speed", "dock_time",
                               "gate_time") if getattr(args, n) is None]
        if missing:
            p.error("the following arguments are required: " + ", ".join(
                "--" + m.replace("_", "-") for m in missing))

    uni = Universe(args.sde)
    start = uni.resolve(args.start)
    if start is None:
        return _err("unknown start '%s'" % args.start)
    end = uni.resolve(args.end)
    if end is None:
        return _err("unknown end '%s'" % args.end)

    if config_mode:
        try:
            out = run_manifest(uni, start, end, args, ship, start_cargo, waypoints)
        except LookupError as e:
            return _err(str(e))
        except ValueError as e:
            return _err(str(e))
        print("\n".join(out))
        return 0

    res = plan(uni, start, end, args)
    if res is None:
        return _err("no route found")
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
