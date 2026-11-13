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
INF = (math.inf, math.inf, math.inf)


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
# Minimal YAML subset reader (mappings, block lists, scalars, flow [] / {})
# ---------------------------------------------------------------------------

def _strip_comment(line):
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(s):
    parts, depth, quote, cur = [], 0, None, []
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur))
    return parts


def _find_colon(s):
    quote = None
    for i, ch in enumerate(s):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == ":" and (i + 1 == len(s) or s[i + 1] in " \t"):
            return i
    return -1


def _scalar(s):
    s = s.strip()
    if not s:
        return None
    if s[0] in "\"'" and s[-1] == s[0] and len(s) >= 2:
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(p) for p in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for p in _split_flow(s[1:-1]):
            c = _find_colon(p + " ")
            d[_scalar(p[:c])] = _scalar(p[c + 1:])
        return d
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(s.replace("_", ""))
    except ValueError:
        pass
    try:
        return float(s.replace("_", ""))
    except ValueError:
        return s


def parse_yaml(text):
    lines = []
    for raw in text.splitlines():
        line = _strip_comment(raw.replace("\t", "    "))
        if line.strip() and line.strip() not in ("---", "..."):
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return None
    val, _ = _parse_block(lines, 0, lines[0][0])
    return val


def _parse_block(lines, i, indent):
    if lines[i][1].startswith("- ") or lines[i][1] == "-":
        return _parse_list(lines, i, indent)
    if _find_colon(lines[i][1]) < 0:
        return _scalar(lines[i][1]), i + 1
    return _parse_map(lines, i, indent)


def _parse_value(lines, i, indent, rest):
    """Value after `key:`; may be inline or a nested block."""
    if rest.strip():
        return _scalar(rest), i
    if i < len(lines) and (lines[i][0] > indent or
                           (lines[i][0] == indent and lines[i][1].startswith("-"))):
        return _parse_block(lines, i, lines[i][0])
    return None, i


def _parse_map(lines, i, indent, out=None):
    out = {} if out is None else out
    while i < len(lines) and lines[i][0] == indent:
        text = lines[i][1]
        if text.startswith("- "):
            break
        c = _find_colon(text)
        if c < 0:
            raise ValueError(f"bad yaml line: {text}")
        key = _scalar(text[:c])
        out[key], i = _parse_value(lines, i + 1, indent, text[c + 1:])
    return out, i


def _parse_list(lines, i, indent):
    out = []
    while i < len(lines) and lines[i][0] == indent and (
            lines[i][1].startswith("- ") or lines[i][1] == "-"):
        item = lines[i][1][1:].lstrip()
        sub_indent = indent + (len(lines[i][1]) - len(item))
        if not item:
            v, i = _parse_value(lines, i + 1, indent, "")
            out.append(v)
        elif item.startswith("- "):
            raise ValueError("nested inline lists unsupported")
        elif _find_colon(item) >= 0 and not item.startswith(("[", "{")):
            c = _find_colon(item)
            d = {}
            d[_scalar(item[:c])], i = _parse_value(lines, i + 1, sub_indent, item[c + 1:])
            d, i = _parse_map(lines, i, sub_indent, d)
            out.append(d)
        else:
            out.append(_scalar(item))
            i += 1
    return out, i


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


def sec_class(u, sid):
    """0 = high-sec, 1 = low-sec, 2 = null-sec (by displayed rounded security)."""
    s = round(u.systems[sid]["security"], 1)
    if s >= 0.5:
        return 0
    if s > 0.0:
        return 1
    return 2


def plan(u, ship, start, end, avoid_unsafe=False):
    """Fastest route; with avoid_unsafe, minimise (null entries, low entries) first."""
    if avoid_unsafe:
        def pen(sid):
            c = sec_class(u, sid)
            return (1, 0) if c == 2 else (0, 1) if c == 1 else (0, 0)
    else:
        def pen(sid):
            return (0, 0)

    def add(cost, dt, sid=None):
        if sid is None:
            return (cost[0], cost[1], cost[2] + dt)
        p = pen(sid)
        return (cost[0] + p[0], cost[1] + p[1], cost[2] + dt)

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

    zero = (0, 0, 0.0)
    dist = {start_node: zero}
    prev = {start_node: None}
    heap = [(zero, 0, start_node)]
    counter = 1
    goal = None

    def relax(node, t, parent):
        nonlocal counter
        if t < dist.get(node, INF):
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
        if t > dist.get(node, INF):
            continue
        if is_goal(node) and node != start_node:
            goal = node
            break
        kind = node[0]
        if kind == "G":
            _, sid, dest = node
            here = u.gates[sid][dest]
            relax(arrive(sid, dest), add(t, ship.gate, dest), node)
            for d2, pos in u.gates[sid].items():
                if d2 != dest:
                    relax(("G", sid, d2), add(t, ship.move(here, pos)), node)
            for st in u.stations_in[sid]:
                relax(("S", st), add(t, ship.move(here, u.stations[st][1]) + ship.dock), node)
        elif kind == "L":
            frm = node[1]
            zid = node_system(u, node)
            here = u.gates[zid][frm]
            relax(arrive(zid, frm), add(t, ship.gate, frm), node)
            for d2, pos in u.gates[zid].items():
                if d2 != frm:
                    leave = max(ship.move(here, pos), ZARZAKH_LOCK)
                    relax(arrive(zid, d2), add(t, leave + ship.gate, d2), ("G", zid, d2, node))
            # Docking keeps the lock; only useful if the station is the goal.
            if end_station is not None and u.stations[end_station][0] == zid:
                relax(("S", end_station),
                      add(t, ship.move(here, u.stations[end_station][1]) + ship.dock), node)
        else:
            st = node[1]
            sid, here = u.stations[st]
            for d2, pos in u.gates[sid].items():
                relax(("G", sid, d2), add(t, ship.dock + ship.move(here, pos)), node)
            for st2 in u.stations_in[sid]:
                if st2 != st:
                    relax(("S", st2), add(t, 2 * ship.dock + ship.move(here, u.stations[st2][1])), node)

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
    return systems, dist[goal][2]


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


EPS = 1e-6


def fmt_m3(v):
    return f"{v:,.2f} m3"


def go_line(u, systems):
    return "GO: " + " -> ".join(
        f"{u.systems[s]['name']} ({fmt_sec(u.systems[s]['security'])})" for s in systems)


def load_yaml_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return parse_yaml(fh.read())
    except OSError as e:
        raise SystemExit(f"Cannot read {path}: {e}")
    except ValueError as e:
        raise SystemExit(f"Invalid YAML in {path}: {e}")


def _num(v, what, allow_none=False):
    if v is None:
        if allow_none:
            return 0.0
        raise SystemExit(f"Missing value: {what}")
    if isinstance(v, bool):
        raise SystemExit(f"Invalid value for {what}: {v}")
    try:
        return float(v)
    except (TypeError, ValueError):
        raise SystemExit(f"Invalid value for {what}: {v}")


def load_config(path, ship_name):
    cfg = load_yaml_file(path)
    if not isinstance(cfg, dict):
        raise SystemExit("Invalid config")
    ships = cfg.get("ships") or {}
    times = cfg.get("times") or {}
    if not isinstance(ships, dict) or not isinstance(times, dict):
        raise SystemExit("Invalid config")
    if ship_name not in ships or not isinstance(ships[ship_name], dict):
        raise SystemExit(f"Unknown ship: {ship_name}")
    s = ships[ship_name]
    align = _num(s.get("align"), "align")
    top = _num(s.get("top_speed"), "top_speed")
    warp = _num(s.get("warp_speed"), "warp_speed")
    cargo = _num(s.get("cargo_size"), "cargo_size")
    dock = _num(times.get("dock"), "dock")
    gate = _num(times.get("gate"), "gate")
    move = _num(times.get("move_cargo"), "move_cargo")
    if align <= 0 or top < 0 or warp <= 0 or cargo < 0 or dock <= 0 or gate <= 0 or move <= 0:
        raise SystemExit("Invalid config values")
    ship = Ship(align, top, warp, dock, gate)
    ship.cargo_size = cargo
    ship.move_cargo = move
    ship.freighter = str(s.get("type", "")).strip().lower() == "freighter"
    return ship


def load_manifest(path):
    if path is None:
        return 0.0, []
    m = load_yaml_file(path)
    if m is None:
        return 0.0, []
    if not isinstance(m, dict):
        raise SystemExit("Invalid manifest")
    start = _num(m.get("start_cargo"), "start_cargo", allow_none=True)
    wps = m.get("waypoints") or []
    if not isinstance(wps, list):
        raise SystemExit("Invalid manifest waypoints")
    out = []
    for w in wps:
        if not isinstance(w, dict) or not w.get("name"):
            raise SystemExit("Invalid manifest waypoint")
        c = _num(w.get("cargo"), "cargo", allow_none=True)
        if c < 0 or start < 0:
            raise SystemExit("Negative cargo")
        out.append((str(w["name"]), c))
    if start < 0:
        raise SystemExit("Negative cargo")
    return start, out


def plan_trips(start, end, start_cargo, waypoints, capacity):
    """Split cargo into trips. Each trip is a list of (location, amount) pickups.

    Waypoint cargo is prioritised (finish waypoints as early as possible);
    remaining room is filled with start cargo, which is picked up first.
    """
    remaining = [[start, start_cargo]] + [[n, c] for n, c in waypoints if c > EPS]
    total = sum(r[1] for r in remaining)
    if total <= EPS:
        return []
    if capacity <= EPS:
        raise SystemExit("Ship has no cargo capacity")
    trips = []
    while any(r[1] > EPS for r in remaining):
        free = capacity
        take = [0.0] * len(remaining)
        for idx in list(range(1, len(remaining))) + [0]:
            if free <= EPS:
                break
            amt = min(remaining[idx][1], free)
            if amt > EPS:
                take[idx] = amt
                free -= amt
        trip = []
        for idx, amt in enumerate(take):
            if amt > EPS:
                remaining[idx][1] -= amt
                if remaining[idx][1] <= EPS:
                    remaining[idx][1] = 0.0
                trip.append((remaining[idx][0], amt))
        trips.append(trip)
    return trips


def check_location(u, name):
    if name not in u.stations and name not in u.system_by_name:
        raise SystemExit(f"Unknown location: {name}")


def haul_main(a):
    ship = load_config(a.config, a.ship)
    start_cargo, waypoints = load_manifest(a.manifest)
    u = Universe(a.sde)
    for loc in [a.start, a.end] + [n for n, c in waypoints if c > EPS]:
        check_location(u, loc)
    trips = plan_trips(a.start, a.end, start_cargo, waypoints, ship.cargo_size)

    out = [f"START: {a.start}"]
    total = 0.0
    state = {"at": a.start, "docked": a.start in u.stations}

    def travel(dest):
        nonlocal total
        if dest == state["at"]:
            return
        systems, t = plan(u, ship, state["at"], dest, avoid_unsafe=ship.freighter)
        total += t
        if state["docked"]:
            out.append("UNDOCK")
        if len(systems) > 1:
            out.append(go_line(u, systems))
        if dest in u.stations:
            out.append(f"DOCK: {dest}")
        state["at"], state["docked"] = dest, dest in u.stations

    if not trips:
        travel(a.end)
        out.append(f"DONE: {fmt_time(total)}")
        print("\n".join(out))
        return 0

    moved = 0.0
    for n, trip in enumerate(trips, 1):
        if n > 1:
            out.append(f"--- TRIP {n} ---")
        hold = 0.0
        for loc, amt in trip:
            travel(loc)
            out.append(f"LOAD: {fmt_m3(amt)}")
            total += ship.move_cargo
            hold += amt
        travel(a.end)
        out.append(f"UNLOAD: {fmt_m3(hold)}")
        total += ship.move_cargo
        moved += hold
    out.append(f"DONE: {fmt_time(total)}")
    out.append(f"MOVED: {fmt_m3(moved)}")
    print("\n".join(out))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan a hauling route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=positive)
    p.add_argument("--top-speed", type=non_negative)
    p.add_argument("--warp-speed", type=positive)
    p.add_argument("--dock-time", type=positive)
    p.add_argument("--gate-time", type=positive)
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    a = p.parse_args(argv)

    if a.config is not None or a.ship is not None or a.manifest is not None:
        if a.config is None or a.ship is None:
            p.error("--config and --ship are required for hauling mode")
        return haul_main(a)
    missing = [f for f in ("align", "top_speed", "warp_speed", "dock_time", "gate_time")
               if getattr(a, f) is None]
    if missing:
        p.error("the following arguments are required: " +
                ", ".join("--" + m.replace("_", "-") for m in missing))
    u = Universe(a.sde)
    ship = Ship(a.align, a.top_speed, a.warp_speed, a.dock_time, a.gate_time)
    systems, total = plan(u, ship, a.start, a.end)

    out = [f"START: {a.start}"]
    if a.start in u.stations and not (a.end == a.start):
        out.append("UNDOCK")
    if len(systems) > 1:
        out.append(go_line(u, systems))
    if a.end in u.stations and a.end != a.start:
        out.append(f"DOCK: {a.end}")
    out.append(f"DONE: {fmt_time(total)}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
